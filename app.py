#!/usr/bin/env python3
"""Atendimento automatizado de orçamentos de tatuagem.

Recebe webhooks oficiais da Meta (Instagram e WhatsApp Cloud API),
aplica as regras do estúdio e responde sem intervenção humana.
Sem credenciais configuradas, roda em modo de simulação (dry-run).
"""
import hashlib
import hmac
import json
import os
import re
import threading
import unicodedata
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

BASE = Path(__file__).resolve().parent
STATE_FILE = Path(os.getenv("STATE_FILE", BASE / "state.json"))
LOCK = threading.Lock()

# Regras passadas pelo Alex
MIN_PRICE = 50
FOREARM_MAX = 700
DISCOUNT_RATE = 0.20
DISCOUNT_THRESHOLD = 300
DEPOSIT_RATE = 0.50
SERVICE_DAYS = "terça, quinta e sábado, das 14h às 22h"
# Tabela editável: valor-base por centímetro conforme complexidade.
PRICE_PER_CM = {"simples": 12, "media": 20, "complexa": 30}

VERIFY_TOKEN = os.getenv("META_VERIFY_TOKEN", "")
APP_SECRET = os.getenv("META_APP_SECRET", "")
GRAPH_VERSION = os.getenv("GRAPH_VERSION", "v21.0")
WHATSAPP_TOKEN = os.getenv("WHATSAPP_TOKEN", "")
WHATSAPP_PHONE_NUMBER_ID = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "")
INSTAGRAM_TOKEN = os.getenv("INSTAGRAM_TOKEN", "")
INSTAGRAM_ACCOUNT_ID = os.getenv("INSTAGRAM_ACCOUNT_ID", "me")
PIX_KEY = os.getenv("PIX_KEY", "")
PIX_BANK = os.getenv("PIX_BANK", "Nubank")
STUDIO_ADDRESS = os.getenv("STUDIO_ADDRESS", "")
ALERT_WHATSAPP_NUMBER = os.getenv("ALERT_WHATSAPP_NUMBER", "")


def load_state():
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return {"conversations": {}, "processed": [], "appointments": []}


def save_state(state):
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def money(value):
    return f"R$ {value:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def parse_size_cm(text):
    match = re.search(r"(\d+(?:[.,]\d+)?)\s*cm", text.lower())
    return float(match.group(1).replace(",", ".")) if match else None


def complexity(text):
    t = text.lower()
    if any(w in t for w in ("realismo", "realista", "colorida", "colorido", "detalhe", "sombreado")):
        return "complexa"
    if any(w in t for w in ("simples", "traço fino", "fineline", "minimalista", "escrita", "frase")):
        return "simples"
    return "media"


def quote(size_cm, text):
    price = size_cm * PRICE_PER_CM[complexity(text)]
    if "antebraço" in text.lower() or "antebraco" in text.lower():
        price = min(price, FOREARM_MAX)
    return max(MIN_PRICE, round(price / 10) * 10)


def parse_schedule(text):
    """Extrai dia (terça/quinta/sábado) e horário (14h-22h) da mensagem."""
    normalized = unicodedata.normalize("NFKD", (text or "").lower())
    normalized = "".join(c for c in normalized if not unicodedata.combining(c))
    day = next((d for d in ("terca", "quinta", "sabado") if d in normalized), None)
    m = re.search(r"\b(1[4-9]|2[0-2])(?:[:h]([0-5]\d)?)?\b", normalized)
    if not day or not m:
        return None
    hour = int(m.group(1)); minute = int(m.group(2) or 0)
    label = {"terca": "terça-feira", "quinta": "quinta-feira", "sabado": "sábado"}[day]
    return f"{label} às {hour:02d}:{minute:02d}"


def is_quote_request(text):
    """O agente só atua quando a pessoa fala em orçamento de tatuagem."""
    normalized = unicodedata.normalize("NFKD", (text or "").lower())
    normalized = "".join(c for c in normalized if not unicodedata.combining(c))
    return any(w in normalized for w in ("orcamento", "tatuagem", "tattoo", "tatuar", "quanto custa", "qual o valor", "qual valor"))


def handle_message(channel, user_id, text, has_image=False):
    """Máquina de estados do atendimento. Retorna a resposta ao cliente."""
    key = f"{channel}:{user_id}"
    with LOCK:
        state = load_state()
        conv = state["conversations"].get(key)
        if conv is not None and conv.get("step") == "done" and is_quote_request(text):
            conv = state["conversations"][key] = {"step": "start"}
        if conv is None:
            if not is_quote_request(text):
                return None
            conv = state["conversations"][key] = {"step": "start"}
        reply = next_reply(conv, text or "", has_image)
        if conv.get("step") == "done" and not conv.get("alerted"):
            conv["alerted"] = True
            appointment = {
                "channel": channel, "client": user_id,
                "schedule": conv.get("schedule", "dia/horário a confirmar"),
                "price": conv.get("price"), "description": conv.get("description", ""),
            }
            state.setdefault("appointments", []).append(appointment)
            alert = (f"🔔 Cliente agendado! {appointment['schedule']}. "
                     f"Valor: {money(appointment['price'] or 0)} (sinal de 50% recebido). "
                     f"Canal: {channel}.")
            print(f"[alerta Alex] {alert}")
            if ALERT_WHATSAPP_NUMBER:
                try:
                    send_whatsapp(ALERT_WHATSAPP_NUMBER, alert)
                except Exception as exc:
                    print(f"falha no alerta: {exc}")
        save_state(state)
        return reply


def next_reply(conv, text, has_image):
    t = text.lower().strip()
    step = conv.get("step", "start")

    if step == "start":
        conv["step"] = "collect"
        if parse_size_cm(text) or has_image:
            return next_reply(conv, text, has_image)
        return ("Olá! Sou o atendimento automatizado do Alex Tattoo. "
                "Para fazer seu orçamento, me manda: a referência da tatuagem, "
                "o tamanho aproximado em centímetros e a parte do corpo.")

    if step == "collect":
        size = parse_size_cm(text)
        if has_image:
            conv["has_reference"] = True
        if size:
            conv["size_cm"] = size
            conv["description"] = text
        if not conv.get("size_cm"):
            return "Recebido! Qual o tamanho aproximado em centímetros e em qual parte do corpo você quer fazer?"
        price = quote(conv["size_cm"], conv.get("description", text))
        conv.update(step="quoted", price=price)
        return (f"Para esse tamanho, o orçamento fica em {money(price)}. "
                f"Atendemos {SERVICE_DAYS}. Quer reservar um horário? "
                "O agendamento é confirmado mediante pagamento de 50% do valor do trabalho.")

    if step == "quoted":
        price = conv["price"]
        wants_discount = any(w in t for w in ("desconto", "melhorar", "abaixa", "mais barato"))
        if wants_discount and price > DISCOUNT_THRESHOLD:
            discounted = round(price * (1 - DISCOUNT_RATE))
            conv.update(step="schedule", price=discounted)
            return (f"Consigo fazer {money(discounted)} com 20% de desconto no pagamento à vista. "
                    f"Atendemos {SERVICE_DAYS}. Qual dia e horário você quer reservar?")
        if wants_discount:
            return (f"Esse valor já está no melhor preço que consigo fazer: {money(price)}. "
                    f"Para confirmar o horário, o sinal é de {money(price * DEPOSIT_RATE)} (50%). "
                    "Você prefere pagar via Pix ou em espécie?")
        schedule = parse_schedule(text)
        if schedule:
            conv.update(step="payment", schedule=schedule)
            return (f"Perfeito, {schedule}! Para confirmar o agendamento, o sinal é de "
                    f"{money(price * DEPOSIT_RATE)} (50% de {money(price)}), e o restante fica "
                    "para o dia da tatuagem. Você prefere pagar via Pix ou em espécie?")
        conv["step"] = "schedule"
        return f"Perfeito! Atendemos {SERVICE_DAYS}. Qual dia e horário você quer reservar?"

    if step == "schedule":
        schedule = parse_schedule(text)
        if not schedule:
            return (f"Me confirma o dia e o horário, por favor: atendemos {SERVICE_DAYS}. "
                    "Exemplo: sábado às 15h.")
        conv.update(step="payment", schedule=schedule)
        price = conv["price"]
        return (f"Perfeito, {schedule}! Para confirmar o agendamento, o sinal é de "
                f"{money(price * DEPOSIT_RATE)} (50% de {money(price)}), e o restante fica "
                "para o dia da tatuagem. Você prefere pagar via Pix ou em espécie?")

    if step == "payment":
        deposit = conv["price"] * DEPOSIT_RATE
        if "pix" in t:
            conv["step"] = "awaiting_deposit"
            pix = PIX_KEY or "(chave Pix a configurar)"
            return (f"A chave Pix é {pix}, {PIX_BANK}. O sinal é de {money(deposit)}. "
                    "Assim que fizer o Pix, me manda o comprovante por aqui para eu confirmar seu horário.")
        if any(w in t for w in ("espécie", "especie", "dinheiro", "pessoalmente")):
            conv["step"] = "awaiting_deposit"
            address = f" Endereço: {STUDIO_ADDRESS}." if STUDIO_ADDRESS else ""
            return (f"Em espécie, você precisa ir ao estúdio antes e entregar os {money(deposit)} do sinal "
                    f"para confirmar o agendamento; sem o sinal, o horário não fica reservado.{address} "
                    f"Atendemos {SERVICE_DAYS}.")
        return "Você prefere pagar o sinal via Pix ou em espécie?"

    if step == "awaiting_deposit":
        if has_image or any(w in t for w in ("paguei", "comprovante", "feito", "enviei")):
            conv["step"] = "done"
            return ("Recebido! Vou confirmar o pagamento do sinal e seu horário fica reservado. "
                    f"Atendemos {SERVICE_DAYS}. Qualquer dúvida, é só chamar por aqui.")
        return "Assim que pagar o sinal, me manda o comprovante por aqui para eu confirmar seu horário."

    return "Obrigado! Qualquer dúvida sobre seu agendamento, é só chamar por aqui."


def send_whatsapp(to, text):
    if not (WHATSAPP_TOKEN and WHATSAPP_PHONE_NUMBER_ID):
        print(f"[dry-run whatsapp] para {to}: {text}")
        return
    url = f"https://graph.facebook.com/{GRAPH_VERSION}/{WHATSAPP_PHONE_NUMBER_ID}/messages"
    payload = {"messaging_product": "whatsapp", "to": to, "type": "text", "text": {"body": text}}
    post_json(url, payload, WHATSAPP_TOKEN)


def send_instagram(to, text):
    if not INSTAGRAM_TOKEN:
        print(f"[dry-run instagram] para {to}: {text}")
        return
    url = f"https://graph.instagram.com/{GRAPH_VERSION}/{INSTAGRAM_ACCOUNT_ID}/messages"
    payload = {"recipient": {"id": to}, "message": {"text": text}}
    post_json(url, payload, INSTAGRAM_TOKEN)


def post_json(url, payload, token):
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        print(f"envio ok: {response.status}")


def already_processed(message_id):
    if not message_id:
        return False
    with LOCK:
        state = load_state()
        if message_id in state["processed"]:
            return True
        state["processed"] = (state["processed"] + [message_id])[-1000:]
        save_state(state)
        return False


def process_payload(payload):
    for entry in payload.get("entry", []):
        # WhatsApp Cloud API
        for change in entry.get("changes", []):
            for msg in change.get("value", {}).get("messages", []):
                if already_processed(msg.get("id")):
                    continue
                text = msg.get("text", {}).get("body", "")
                reply = handle_message("whatsapp", msg["from"], text, msg.get("type") == "image")
                if reply:
                    send_whatsapp(msg["from"], reply)
        # Instagram Messaging API
        for event in entry.get("messaging", []):
            msg = event.get("message", {})
            if not msg or msg.get("is_echo") or already_processed(msg.get("mid")):
                continue
            sender = event["sender"]["id"]
            reply = handle_message("instagram", sender, msg.get("text", ""), bool(msg.get("attachments")))
            if reply:
                send_instagram(sender, reply)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        params = parse_qs(urlparse(self.path).query)
        if (params.get("hub.mode") == ["subscribe"]
                and VERIFY_TOKEN
                and params.get("hub.verify_token") == [VERIFY_TOKEN]):
            body = params.get("hub.challenge", [""])[0].encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)
        elif urlparse(self.path).path == "/appointments" and VERIFY_TOKEN and self.headers.get("X-Alert-Token") == VERIFY_TOKEN:
            body = json.dumps(load_state().get("appointments", []), ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
        elif urlparse(self.path).path == "/health":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")
        else:
            self.send_response(403)
            self.end_headers()

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length)
        if APP_SECRET:
            expected = "sha256=" + hmac.new(APP_SECRET.encode(), raw, hashlib.sha256).hexdigest()
            if not hmac.compare_digest(expected, self.headers.get("X-Hub-Signature-256", "")):
                self.send_response(403)
                self.end_headers()
                return
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"EVENT_RECEIVED")
        try:
            process_payload(json.loads(raw or b"{}"))
        except Exception as exc:  # nunca derruba o webhook
            print(f"erro ao processar webhook: {exc}")

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    port = int(os.getenv("PORT", "8080"))
    print(f"Atendimento automatizado ouvindo na porta {port}")
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()

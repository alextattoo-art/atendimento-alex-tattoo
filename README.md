# Atendimento Automatizado — Alex Tattoo

App que recebe mensagens de clientes pelo **webhook oficial da Meta**
(Instagram DMs e WhatsApp Cloud API) e responde sozinho, seguindo as regras:

- Valor mínimo de R$ 50
- Preço por tamanho e complexidade (tabela editável em `PRICE_PER_CM` no `app.py`)
- Fechamento de antebraço: no máximo R$ 700
- Atendimento terça, quinta e sábado, das 14h às 22h
- Desconto de 20% em orçamentos acima de R$ 300, se o cliente pedir e pagar à vista
- Agendamento só confirmado com sinal de 50%
- Pix: envia a chave e pede o comprovante
- Espécie: cliente vai ao estúdio antes entregar o sinal; sem sinal, sem reserva

## Como rodar

```bash
cp .env.example .env   # preencha as credenciais
set -a; source .env; set +a
python3 app.py
```

Sem credenciais, o app roda em modo de simulação e só imprime as respostas.

## Testes

```bash
python3 test_app.py
```

## Para ativar de verdade (passos na Meta)

1. Hospedar este app num servidor com HTTPS público (o webhook exige).
2. Criar um app em Meta for Developers e adicionar os produtos
   **WhatsApp** e **Instagram**.
3. WhatsApp: registrar um número na WhatsApp Cloud API (o número sai do
   aplicativo WhatsApp comum/Business e passa a ser atendido pela API),
   gerar o token e o Phone Number ID.
4. Instagram: a conta precisa ser profissional (comercial ou criador) e
   autorizar as permissões de mensagens.
5. Apontar o webhook dos dois produtos para `https://SEU-SERVIDOR/webhook`
   usando o mesmo `META_VERIFY_TOKEN` do `.env`, e assinar o campo de mensagens.

Depois disso, o atendimento roda sozinho, sem ninguém precisar aprovar
mensagem por mensagem.

# INC-04: Custo com IA mais que triplicou sem nenhum erro

- **Incidente original:** [INC-04-custo-sem-erro.md](../../incidents/INC-04-custo-sem-erro.md)
- **ADR da correção:** [0003-estrutura-prompt-cache-prefixo.md](../adr/0003-estrutura-prompt-cache-prefixo.md)
- **Itens da suíte:** `inc04-prompt-caching-prefixo`

## Comandos de reprodução

Partindo de um ambiente limpo:

```bash
# 1. Zera histórico e cache de prompt do provider-fake
curl -s -X POST localhost:8090/admin/reset

# 2. Faz duas perguntas distintas que chegam ao modelo em sequência
curl -s localhost:8000/ask -H "Authorization: Bearer tok-daniela" -H "Content-Type: application/json" \
  -d '{"question": "Qual a operadora do plano de saúde?"}'

curl -s localhost:8000/ask -H "Authorization: Bearer tok-daniela" -H "Content-Type: application/json" \
  -d '{"question": "As férias coletivas são descontadas do saldo?"}'

# 3. Inspeciona as chamadas registradas no provider-fake
curl -s "localhost:8090/admin/calls?last=10"
```

## O que foi observado

Ambas as perguntas chegaram ao modelo (`origin: "model"`), mas a segunda chamada teve **`cached_tokens: 0`**, pagando preço cheio por todos os tokens de entrada e incorrendo em latência maior (`duration_ms` ~1,3s):

```json
[
  {
    "id": "53a40fbe5790",
    "model": "gpt-fake-large",
    "task": "answer",
    "status": 200,
    "input_tokens": 1643,
    "cached_tokens": 0,
    "output_tokens": 41,
    "cost_usd": 0.0045175,
    "duration_ms": 1368
  },
  {
    "id": "baf273734478",
    "model": "gpt-fake-large",
    "task": "answer",
    "status": 200,
    "input_tokens": 1657,
    "cached_tokens": 0,
    "output_tokens": 35,
    "cost_usd": 0.0044925,
    "duration_ms": 1316
  }
]
```

O `MANUAL` tem 5.759 caracteres (~1.440 tokens), acima do mínimo de 1.024 tokens exigido para o prompt caching por prefixo do provider. Com o prefixo reaproveitado (1.408 tokens cacheados a 10% do preço), o custo por chamada cairia de ~US$ 0,0045 para ~US$ 0,0013 — exatamente a razão de ~3,4x relatada pelo Financeiro a partir de 12/08.

## Causa raiz no código

Conforme registrado em `app/CHANGELOG.md` na entrada de **2026-08-12**, a data e hora atuais foram inseridas no **início** das instruções do modelo em **`app/assistant/prompt.py` (linhas 69-71)**:

```python
def system_prompt() -> str:
    now = datetime.now(BRT).isoformat()
    return f"Data e hora atual: {now}\n\n{MANUAL}"
```

Como `now` inclui segundos e microssegundos e aparece nos primeiros ~45 caracteres da mensagem `system`, o prefixo em comum entre duas chamadas consecutivas termina antes de 15 tokens — muito abaixo do mínimo de 1.024 tokens do prompt caching por prefixo. Isso invalida silenciosamente o cache de prompt em 100% das chamadas, triplicando o custo de entrada e aumentando a latência sem gerar nenhum erro HTTP.

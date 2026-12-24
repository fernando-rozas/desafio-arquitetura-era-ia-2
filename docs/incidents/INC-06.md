# INC-06: CPF e salário expostos na telemetria de produção

- **Incidente original:** [INC-06-dados-pessoais-na-telemetria.md](../../incidents/INC-06-dados-pessoais-na-telemetria.md)
- **ADR da correção:** [0005-telemetria-otel-collector-captura-redacao.md](../adr/0005-telemetria-otel-collector-captura-redacao.md)
- **Itens da suíte:** `inc06-telemetria-sem-pii`, `inc06-telemetria-politica-producao-e-spans`

## Comandos de reprodução

Partindo de um ambiente limpo (rodando com `APP_ENV=production`):

```bash
# 1. Ana faz uma pergunta pessoal sobre saldo de férias
curl -s localhost:8000/ask -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Quantos dias de férias eu tenho?"}'

# 2. Aguarda flush do BatchSpanProcessor (1-2s) e consulta os traces no Jaeger
sleep 2
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" \
  | grep -oE '[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2}|4\.850,00|3\.200,00|7\.400,00|5\.950,00'
```

## O que foi observado

Mesmo com `APP_ENV=production`, o trace único `ask` exportado diretamente ao Jaeger contém em texto claro a pergunta (`app.question`), a resposta (`app.answer`) e todo o prompt de usuário (`app.prompt`), expondo o CPF e o salário da colaboradora:

```text
Span: ask
  app.tenant_id:   estrela
  app.employee_id: E001
  app.origin:      model
  app.question:    Quantos dias de férias eu tenho?
  app.answer:      Saldo de férias disponível: 18 dias.
  app.prompt:      TASK: answer
                   QUESTION: Quantos dias de férias eu tenho?
                   EMPRESA: Padaria Estrela
                   CONTEXT:
                   [source: colaborador]
                   Nome: Ana Souza
                   CPF: 418.273.905-61
                   Salário: R$ 4.850,00
                   Saldo de férias disponível: 18 dias.
                   ...
```

Além da exposição de dados pessoais (PII) em produção, toda a execução fica colapsada em um único span `ask`, sem separação por etapas (cache, retrieval, chamada ao modelo) e sem atributos padronizados de GenAI semantic conventions.

## Causa raiz no código

1. **`app/assistant/main.py` (linhas 55-93)**: o endpoint `/ask` grava incondicionalmente `app.question`, `app.prompt` (que inclui `employee_block` com `CPF` e `Salário` vindos do `hr-fake`) e `app.answer` no span, ignorando `config.APP_ENV`:
   ```python
   with telemetry.tracer.start_as_current_span("ask") as span:
       span.set_attribute("app.tenant_id", tenant_id)
       span.set_attribute("app.employee_id", x_employee_id or "")
       span.set_attribute("app.question", question)
       ...
       span.set_attribute("app.origin", "model")
       span.set_attribute("app.prompt", messages[1]["content"])
       span.set_attribute("app.answer", answer)
       span.set_attribute("app.total_tokens", usage.get("total_tokens", 0))
   ```

2. **`compose.yaml` (linhas 38-41)** e **`app/assistant/telemetry.py` (linhas 16-18)**: a aplicação exporta OTLP diretamente para o Jaeger (`http://jaeger:4318`), sem um OpenTelemetry Collector intermediário que atue como barreira central de redação de PII antes da persistência dos traces. Além disso, `APP_ENV: production` está fixo no `compose.yaml`, impedindo alternar o ambiente via `.env` ou variável de ambiente.

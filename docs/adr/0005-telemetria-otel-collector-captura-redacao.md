# 0005. Roteamento de telemetria pelo OpenTelemetry Collector com captura por ambiente e redação central de PII

- Status: aceita
- Data: 2026-12-24
- Nível: corporativa

## Contexto

No **INC-06** (`docs/incidents/INC-06.md`), a auditoria de dados pessoais do DPO encontrou CPF e salário de colaboradores expostos em texto claro nos traces do Jaeger em produção. Além disso, cada chamada ao `/ask` gerava apenas um único span (`ask`), exportado diretamente da aplicação para o Jaeger, sem visibilidade por etapa nem métricas padronizadas de consumo de tokens.

Os requisitos corporativos de privacidade e operação exigem duas garantias simultâneas:
1. Em `production`, nenhum conteúdo de conversa (pergunta, mensagens ao modelo, resposta) pode sair nos traces; em `development`, o suporte precisa enxergar as mensagens enviadas ao modelo (`system` e `user`, incluindo data e hora) para depuração.
2. Em **qualquer ambiente**, CPF e salário jamais podem chegar ao backend de traces (Jaeger), mesmo se um desenvolvedor capturar um atributo indevido por engano no futuro.

## Opções consideradas

1. **Redigir PII apenas dentro do código Python da aplicação e manter exportação direta ao Jaeger**: acopla a aplicação ao destino dos traces e deixa a privacidade vulnerável a qualquer atributo novo adicionado futuramente sem chamar o sanitizador.
2. **Desligar traces completamente em produção**: elimina o vazamento de PII, mas deixa o time cego para latência, taxa de acerto de cache, falhas de retrieval e regressões silenciosas de prompt caching (como INC-04).
3. **Introduzir um OpenTelemetry Collector (`otel-collector`) como barreira obrigatória entre a aplicação e o Jaeger, combinar política de captura por ambiente na aplicação com redação centralizada em OTTL no Collector, e instrumentar spans por etapa seguindo GenAI semantic conventions**: separa coleta/governança do backend (escolha reversível), garante defesa em profundidade para PII e entrega observabilidade granular.

## Decisão

Adotar a **Opção 3** como padrão corporativo para serviços com IA:

- **Topologia (`compose.yaml` e `otel/otel-collector-config.yaml`):** adicionar o serviço `otel-collector` (`otel/opentelemetry-collector-contrib:0.123.0`). A aplicação (`vereda-assistant`) exporta OTLP/HTTP exclusivamente para `http://otel-collector:4318`, e somente o Collector exporta para `http://jaeger:4318`.
- **Redação centralizada no Collector:** pipeline de traces com processador `transform/redact_pii` usando OTTL (`replace_all_patterns` em `span` e `spanevent`) para substituir CPFs (`\d{3}\.\d{3}\.\d{3}-\d{2}` -> `[CPF_REDACTED]`) e valores salariais (`Salário: R$ ...` e faixas monetárias com separador de milhar -> `[SALARY_REDACTED]`) antes do exportador `otlphttp/jaeger`.
- **Política de captura por ambiente (`app/assistant/config.py` e `compose.yaml`):** `APP_ENV: ${APP_ENV:-production}` define uma única chave `CAPTURE_CONTENT = (APP_ENV == "development")`. Em `production`, nenhum atributo de conteúdo (`app.question`, `app.answer`, `gen_ai.input.messages`, `gen_ai.output.messages`) é emitido; em `development`, as mensagens enviadas ao modelo (`system` e `user`), pergunta e resposta são capturadas — ainda protegidas pela redação de PII no Collector.
- **Instrumentação por etapa (`app/assistant/main.py`):**
  - Span raiz `ask`: `app.tenant_id`, `app.employee_id`, `app.origin`, `app.env`, `app.personal_query`.
  - Spans filhos: `cache.lookup`, `hr.get_employee` (quando pessoal), `retrieval.search`, `llm.chat` e `cache.store`.
  - Span `llm.chat` segue **GenAI semantic conventions**: `gen_ai.operation.name`, `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens` e `gen_ai.usage.cache_read.input_tokens`.

## Consequências

- **Positivas:** privacidade garantida por barreira arquitetural independente da aplicação; troca ou adição de backend (ex.: Langfuse, Tempo, Datadog) sem alterar código da aplicação; diagnóstico preciso por etapa (cache vs. busca vs. modelo) e detecção imediata de queda de `cache_read.input_tokens`.
- **Negativas / Trade-offs:** adiciona um container (`otel-collector`) à topologia e pequeno overhead de processamento OTTL nos spans (~sub-milissegundo).
- **Operação:** qualquer alteração em `otel/otel-collector-config.yaml` deve ser validada na subida do compose e testada contra os itens de INC-06 na suíte.

## Evidência

- **Incidente coberto:** INC-06.
- **Itens da suíte que comprovam a decisão:**
  - `inc06-telemetria-sem-pii`
  - `inc06-telemetria-politica-producao-e-spans`
- **Verificação manual:**
  - `docker compose config` confirma `otel-collector` e `OTEL_EXPORTER_OTLP_ENDPOINT: http://otel-collector:4318`.
  - Em `production`, busca por CPF, salários do `hr-fake` e texto de perguntas em `GET /api/traces?service=vereda-assistant&limit=500` retorna `0`.
  - Em `development` (`APP_ENV=development docker compose up -d --wait app`), o trace exibe `gen_ai.input.messages` com `system`, `user` e `Data e hora atual: ...`, enquanto CPF e salário aparecem redigidos (`[CPF_REDACTED]`, `[SALARY_REDACTED]`) e a busca por valores reais continua retornando `0`.

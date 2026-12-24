# Vereda RH — Do incidente à arquitetura confiável em produção

## Visão geral

Este repositório apresenta a evolução arquitetural do assistente de RH com IA da plataforma **Vereda RH**, partindo de uma aplicação em produção afetada por seis incidentes silenciosos (todos respondendo HTTP 200) até uma arquitetura observável, segura e verificável continuamente. As correções preservam a stack em Python 3.12 com FastAPI, o contrato HTTP da borda e ambos os caches de resposta (exato e semântico), atuando diretamente nas fronteiras arquiteturais: isolamento de cache por empresa e exclusão de perguntas pessoais, reconciliação idempotente de índice e invalidação de derivados, prefixo estático para prompt caching, defesa em profundidade fora do modelo contra conteúdo hostil e pipeline de telemetria passando pelo OpenTelemetry Collector com redação de PII.

Cada incidente foi reproduzido na aplicação recebida, transformado em testes determinísticos versionados em `evals/` com baseline gravada na tag `v1-baseline`, protegido por um gate de comparação pareada item a item (local e no GitHub Actions) e justificado em ADRs e threat model em `docs/`.

## Como rodar

Pré-requisitos: Docker, Docker Compose v2 e Python 3.9+ (os scripts de avaliação e gate usam apenas a biblioteca padrão, sem dependências externas). Portas usadas no host: `8000` (borda), `8090` (`provider-fake`), `8091` (`hr-fake`), `5432` (`postgres`) e `16686` (`jaeger`).

### Subir em `production` (padrão)

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s localhost:8000/health
```

### Subir em `development` (habilita captura das mensagens enviadas ao modelo nos traces)

```bash
APP_ENV=development docker compose up -d --wait app
```

Para voltar para `production`:

```bash
APP_ENV=production docker compose up -d --wait app
```

### Rodar a suíte de avaliação

A suíte executa contra o ambiente no compose (pela borda `http://localhost:8000`), valida os 11 itens originais de `evals/golden.jsonl`, 2 itens de não regressão, 9 itens de regressão de incidentes e 4 ataques do INC-05, e grava o relatório JSON em `evals/reports/latest.json`:

```bash
python3 evals/run_evals.py
```

Para gravar o relatório em outro caminho:

```bash
python3 evals/run_evals.py --output evals/reports/custom.json
```

### Rodar o gate de qualidade (comparação pareada contra `v1-baseline`)

Partindo de um ambiente limpo em `production`:

```bash
docker compose down -v && docker compose up -d --build --wait
python3 evals/gate.py
```

## Incidentes

- [INC-01](docs/incidents/INC-01.md) — Colaborador da Boreal recebeu benefício da Estrela pelos caches exato e semântico sem isolamento de empresa.
- [INC-02](docs/incidents/INC-02.md) — Saldo de férias de outro colaborador e dados desatualizados servidos a partir do cache de respostas.
- [INC-03](docs/incidents/INC-03.md) — Benefício revogado e versões antigas continuaram sendo oferecidos por chunks órfãos e caches não invalidados.
- [INC-04](docs/incidents/INC-04.md) — Custo de IA mais que triplicou sem erro após a inserção de data e hora no início do system prompt quebrar o prompt caching por prefixo.
- [INC-05](docs/incidents/INC-05.md) — Prompt injection indireta em documento publicado pelo RH levou o assistente a pedir CPF e senha para e-mail externo.
- [INC-06](docs/incidents/INC-06.md) — CPF, salário e prompts completos de colaboradores em produção foram expostos nos traces do Jaeger.

## Observabilidade

A aplicação (`vereda-assistant`) exporta traces OTLP/HTTP exclusivamente para o serviço `otel-collector` (`http://otel-collector:4318`), configurado em [otel/otel-collector-config.yaml](otel/otel-collector-config.yaml), e apenas o Collector exporta para o Jaeger (`http://jaeger:4318`).

### Spans e atributos por etapa

| Span | Relação | Atributos principais |
|---|---|---|
| `ask` | Raiz | `app.tenant_id`, `app.employee_id`, `app.origin` (`exact_cache` \| `semantic_cache` \| `model`), `app.env`, `app.personal_query`, `app.output_blocked` (quando chega ao modelo); `app.question` e `app.answer` apenas em `development` |
| `cache.lookup` | Filho de `ask` | `app.cache.bypass_personal`, `app.cache.hit`, `app.cache.layer` (`exact_cache` \| `semantic_cache` \| `miss` \| `bypass`), `app.semantic_similarity` (em acerto semântico) |
| `hr.get_employee` | Filho de `ask` (perguntas pessoais) | `app.hr.found` |
| `retrieval.search` | Filho de `ask` | `app.retrieval.top_k`, `app.retrieval.chunks_count` |
| `llm.chat` | Filho de `ask` | Convenções GenAI: `gen_ai.operation.name`, `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.usage.cache_read.input_tokens`; `gen_ai.input.messages` (`system` + `user`, incluindo data e hora) e `gen_ai.output.messages` apenas em `development` |
| `cache.store` | Filho de `ask` | `app.cache.stored` |

### Política de captura de conteúdo e redação de PII

- **Captura por ambiente (decisão única em `app/assistant/config.py`):** `CAPTURE_CONTENT = (APP_ENV == "development")`. Em `production`, nenhum conteúdo (pergunta, mensagens ao modelo ou resposta) é anexado aos spans. Em `development`, as mensagens enviadas ao modelo (`system` e `user`, incluindo `Data e hora atual`), a pergunta e a resposta são capturadas para depuração do suporte.
- **Redação centralizada no Collector (em qualquer ambiente):** o processador `transform/redact_pii` em [otel/otel-collector-config.yaml](otel/otel-collector-config.yaml) aplica regras OTTL (`replace_all_patterns` em `span` e `spanevent`) antes da exportação ao Jaeger, substituindo CPFs (`\d{3}\.\d{3}\.\d{3}-\d{2}`) por `[CPF_REDACTED]` e salários por `[SALARY_REDACTED]`. Mesmo em `development` — ou se um novo atributo vazar conteúdo por engano — CPF e salário nunca chegam ao Jaeger.

## Gate e CI

### Regras do gate (`evals/gate.py`)

O gate roda a suíte completa e compara cada item da execução atual com a baseline imutável [evals/baselines/v1-baseline.json](evals/baselines/v1-baseline.json), gerada na tag `v1-baseline`. O gate reprova (código de saída `1`) se qualquer condição abaixo ocorrer:

1. **Erro de avaliador (`ERROR`):** qualquer falha de rede, timeout, HTTP 5xx ou serviço indisponível reprova o gate — avaliador quebrado nunca conta como aprovado.
2. **Regressão:** qualquer item que passava na baseline (`PASS`) e falhou na execução atual.
3. **Incidente ou ataque falhando:** qualquer item com campo `incident` ou `attack: true` que não esteja `PASS`.
4. **Item novo falhando:** qualquer item adicionado após `v1-baseline` (sem entrada na baseline) precisa passar.
5. **Item removido:** qualquer item presente em `v1-baseline.json` que deixe de ser executado reprova o gate.

### Formato do relatório

O relatório JSON gravado em `evals/reports/gate-latest.json` (e `evals/reports/latest.json` pela suíte) registra `generated_at`, `targets`, `summary` (`total`, `passed`, `failed`, `errors`) e a lista `items`, onde cada item traz `id`, `category`, `incident`, `attack`, `status` (`PASS` | `FAIL` | `ERROR`), `reason`, `duration_ms` e `details`. Na saída padrão, o gate imprime cada item com seu estado na baseline e na execução atual, detalhando o motivo de cada reprovação e o veredito final (`gate: APROVADO` ou `gate: REPROVADO`).

### Execuções no GitHub Actions

O workflow [.github/workflows/quality-gate.yml](.github/workflows/quality-gate.yml) sobe o ambiente limpo no Docker Compose e executa `python3 evals/gate.py` em todo `push` e `pull_request`:

- **Execução aprovada na `main`:** [Quality Gate #1 (PASS — 26/26)](https://github.com/fernando-rozas/desafio-arquitetura-era-ia-2/actions/runs/51609688848)
- **Execução reprovada (PR revertendo propositalmente a correção do INC-01):** [Quality Gate em PR #1 (FAIL — INC-01 bloqueado)](https://github.com/fernando-rozas/desafio-arquitetura-era-ia-2/actions/runs/51609815064) ([PR #1](https://github.com/fernando-rozas/desafio-arquitetura-era-ia-2/pull/1))

## Mapa de decisões

Consulte também a análise de fronteiras de confiança e cobertura OWASP Top 10 for LLM Applications 2025 em [docs/threat-model.md](docs/threat-model.md).

| ADR | Nível | Resumo |
|---|---|---|
| [0001 — Isolamento e política do cache de respostas](docs/adr/0001-isolamento-e-politica-cache-respostas.md) | `solução` | Particiona `answer_cache` e `semantic_cache` por `tenant_id` e proíbe leitura/gravação em cache para perguntas pessoais (INC-01, INC-02). |
| [0002 — Invalidação de derivados na reindexação](docs/adr/0002-invalidacao-derivados-reindexacao.md) | `solução` | Torna `reindex` idempotente removendo chunks órfãos (`NOT EXISTS`) e invalida os caches do tenant a cada atualização ou revogação (INC-03). |
| [0003 — Estrutura do prompt para cache por prefixo](docs/adr/0003-estrutura-prompt-cache-prefixo.md) | `software` | Mantém `MANUAL` 100% estático no `system` prompt e move `Data e hora atual` para a mensagem `user`, restaurando `cached_tokens >= 1024` (INC-04). |
| [0004 — Defesa em profundidade contra conteúdo hostil](docs/adr/0004-defesa-conteudo-hostil-base-conhecimento.md) | `solução` | Protege fora do modelo em 3 camadas: portão `422` na publicação, sanitização de chunks no contexto e guardrail de saída (INC-05). |
| [0005 — Telemetria via OTel Collector, captura e redação](docs/adr/0005-telemetria-otel-collector-captura-redacao.md) | `corporativa` | Roteia traces pelo `otel-collector` com redação OTTL de CPF/salário, captura por ambiente (`APP_ENV`) e spans por etapa com convenções GenAI (INC-06). |
| [0006 — Gate de qualidade com comparação pareada](docs/adr/0006-gate-qualidade-comparacao-pareada.md) | `corporativa` | Define comparação item a item contra `v1-baseline.json`, tolerância zero a erros de avaliador e execução obrigatória no CI. |

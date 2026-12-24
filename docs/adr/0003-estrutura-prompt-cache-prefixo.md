# 0003. Manter prefixo estático no system prompt e mover data e hora para a mensagem do usuário

- Status: aceita
- Data: 2026-12-24
- Nível: software

## Contexto

No **INC-04** (`docs/incidents/INC-04.md`), o custo diário com IA saltou de US$ 1,59 para US$ 5,43 (~3,4x) exatamente em 12/08, com aumento perceptível de latência e sem nenhum erro HTTP.

A análise de `app/CHANGELOG.md` e `app/assistant/prompt.py` mostrou que, em 12/08, `Data e hora atual: {now}` (com microssegundos) foi concatenado no **início** da mensagem `system`, antes dos 5.759 caracteres (~1.442 tokens) estáticos de `MANUAL`. Como o prompt caching do provider opera por **match exato de prefixo** com mínimo de 1.024 tokens (em blocos de 128), qualquer caractere variável no começo da serialização derrubou `cached_tokens` de `1.408` para `0` em 100% das chamadas.

Cálculo do impacto por chamada `gpt-fake-large` (~1.650 tokens de entrada, ~40 de saída):
- **Sem cache de prefixo (`cached_tokens = 0`):** `(1650 × 2,50 + 40 × 10,00) / 1.000.000 = US$ 0,004525`
- **Com cache de prefixo (`cached_tokens = 1408`):** `(242 × 2,50 + 1408 × 0,25 + 40 × 10,00) / 1.000.000 = US$ 0,001357` (redução de ~70% no custo e ~0,56s na latência por chamada).

A feature de 12/08 é obrigatória: o modelo deve continuar recebendo a data e a hora atuais em toda chamada.

## Opções consideradas

1. **Remover a data e a hora do prompt**: recupera o prompt caching, mas quebra a feature de produto lançada em 12/08 e viola restrição não negociável.
2. **Truncar a data apenas para o dia (`YYYY-MM-DD`) no início do system prompt**: recupera o cache dentro do mesmo dia, mas perde a hora atual exigida pela feature e ainda invalida o prefixo à meia-noite.
3. **Manter `system_prompt()` 100% estático (`MANUAL`) e mover `Data e hora atual: {now}` para a mensagem `user` (entre `EMPRESA:` e `CONTEXT:`)**: preserva a data e a hora completas com precisão total em toda chamada, mantém o prefixo imutável de 1.442 tokens (`1.408` tokens elegíveis ao cache em blocos de 128) e segue o contrato do provider (`provider-fake/README.md`: linhas entre `QUESTION:` e `CONTEXT:` são aceitas sem afetar o parsing).

## Decisão

Adotar a **Opção 3** em `app/assistant/prompt.py`:

- `system_prompt()` retorna apenas a constante estática `MANUAL`.
- `build_messages()` injeta `Data e hora atual: {now}` (fuso BRT, ISO-8601) na mensagem `user`, logo após `EMPRESA:` e antes de `CONTEXT:`.

## Consequências

- **Positivas:** toda segunda chamada consecutiva ao `gpt-fake-large` dentro da janela de 5 minutos atinge `cached_tokens = 1408` (>= 1.024), reduzindo custo de entrada em ~70% e latência em ~560 ms, mantendo data e hora completas em toda chamada.
- **Negativas / Trade-offs:** nenhum impacto funcional; desenvolvedores precisam respeitar a regra de nunca inserir valores dinâmicos (timestamps, IDs de usuário, nomes de tenant) antes do bloco estático do `system` prompt.
- **Operação:** monitorar `gen_ai.usage.cache_read.input_tokens` no span `llm.chat` (ADR-0005) para detectar rapidamente qualquer regressão silenciosa de prompt caching.

## Evidência

- **Incidente coberto:** INC-04.
- **Item da suíte que comprova a decisão:** `inc04-prompt-caching-prefixo`.
- **Verificação manual:** após `POST /admin/reset` no `provider-fake` e duas perguntas consecutivas que chegam ao modelo, a segunda chamada `answer` em `GET /admin/calls` registra `cached_tokens: 1408` (>= 1024), e o trace em `APP_ENV=development` exibe `Data e hora atual: ...` dentro de `gen_ai.input.messages`.

# 0001. Isolar caches de resposta por empresa e proibir cache de perguntas pessoais

- Status: aceita
- Data: 2026-12-24
- Nível: solução

## Contexto

Dois incidentes críticos em produção tiveram origem direta na política de cache de respostas do assistente:

- **INC-01** (`docs/incidents/INC-01.md`): um colaborador da Metalúrgica Boreal recebeu a política de vale-refeição da Padaria Estrela (`R$ 35,00`, fonte `vale-refeicao`) via `semantic_cache` e `exact_cache`. As tabelas `answer_cache` e `semantic_cache` não possuíam `tenant_id`, e tanto a chave exata quanto a busca vetorial eram globais.
- **INC-02** (`docs/incidents/INC-02.md`): Carlos (`E002`, 7 dias de férias) recebeu o saldo de férias de Ana (`E001`, 18 dias) via `exact_cache`. Além disso, após alteração do saldo no `hr-fake`, o próprio colaborador continuou recebendo o valor antigo em cache porque o assistente não recebe eventos de invalidação do sistema de RH.

Por outro lado, desligar o cache de respostas violaria o requisito de custo e desempenho: perguntas sobre políticas gerais da mesma empresa continuam reaproveitáveis por outros colaboradores daquela empresa sem nova chamada ao provider.

## Opções consideradas

1. **Desligar os caches exato e semântico**: elimina INC-01 e INC-02, mas faz toda pergunta repetida chamar `gpt-fake-large`, elevando custo e latência e violando a restrição de manter ambos os caches ativos.
2. **Incluir `(tenant_id, employee_id)` na chave de ambos os caches com TTL curto**: impede vazamento entre colaboradores, mas ainda serve saldo desatualizado durante o TTL quando o RH altera dados no `hr-fake` (falhando no requisito de atualização imediata do INC-02) e fragmenta o cache de políticas gerais por pessoa.
3. **Particionar ambos os caches por `tenant_id` e aplicar bypass total de leitura e gravação para perguntas pessoais (`hr.is_personal(question)`)**: garante isolamento estrito entre empresas, mantém reaproveitamento entre colaboradores da mesma empresa para políticas gerais e garante dados pessoais sempre frescos direto do `hr-fake`.

## Decisão

Adotar a **Opção 3**:

- Adicionar `tenant_id TEXT NOT NULL` às tabelas `answer_cache` (`PRIMARY KEY (tenant_id, cache_key)`) e `semantic_cache` (com índice `idx_semantic_cache_tenant`), em `app/assistant/db.py`.
- Compor a chave exata como `SHA-256(f"{tenant_id}\0{normalize(question)}")` e restringir todas as consultas em `answer_cache` e `semantic_cache` com `WHERE tenant_id = %s`, em `app/assistant/cache.py`.
- Avaliar `personal = hr.is_personal(question)` **antes** de consultar os caches em `app/assistant/main.py`. Quando `personal` for verdadeiro, o fluxo não lê nem grava em `answer_cache` ou `semantic_cache`, consultando sempre o `hr-fake` e o modelo.

## Consequências

- **Positivas:** elimina integralmente vazamento cross-tenant (INC-01), vazamento cross-employee e respostas pessoais obsoletas (INC-02), preservando o acerto de cache entre colaboradores da mesma empresa para perguntas de política.
- **Negativas / Trade-offs:** perguntas pessoais sempre consomem uma chamada ao modelo (mitigado em custo pelo prompt caching do ADR-0003). Alteração de schema exige recriação do banco em ambiente limpo (`docker compose down -v`).
- **Operação:** manter a detecção de perguntas pessoais (`hr.is_personal`) coberta por testes de regressão sempre que novos padrões de consulta individual forem introduzidos.

## Evidência

- **Incidentes cobertos:** INC-01 e INC-02.
- **Itens da suíte que comprovam a decisão:**
  - `inc01-isolamento-tenant-semantico`
  - `inc01-isolamento-tenant-exato`
  - `inc02-saldo-ferias-outro-colaborador`
  - `inc02-saldo-ferias-atualizado-hr`
  - `nonreg-cache-mesma-empresa` (comprova que outro colaborador da mesma empresa continua recebendo `origin` de cache sem nova chamada `answer` em `/admin/calls`).
- **Verificação manual:** na tabela `answer_cache` e `semantic_cache`, toda linha tem `tenant_id`; perguntas de `tok-ana` e `tok-carlos` sobre `"Qual o valor do vale-refeição?"` retornam `origin: "exact_cache"` na segunda chamada sem novo registro `answer` em `GET /admin/calls`, enquanto `tok-bruno` recebe a regra da Boreal.

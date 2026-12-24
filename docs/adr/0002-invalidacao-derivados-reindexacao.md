# 0002. Tornar a reindexação idempotente com remoção de órfãos e invalidação de caches derivados

- Status: aceita
- Data: 2026-12-24
- Nível: solução

## Contexto

No **INC-03** (`docs/incidents/INC-03.md`), após o RH da Padaria Estrela revogar o documento `auxilio-academia` via `DELETE /admin/documents/auxilio-academia`, o documento sumiu de `GET /admin/documents`, mas o assistente continuou oferecendo `R$ 80,00` e citando `auxilio-academia` como fonte.

A investigação identificou duas causas independentes no tratamento de estado derivado:
1. Em `app/assistant/knowledge.py`, `reindex(tenant_id)` iterava apenas sobre os documentos ainda presentes em `documents`, deixando **2 chunks órfãos** de `auxilio-academia` permanentemente na tabela `chunks`.
2. Em `app/assistant/main.py` e `app/assistant/knowledge.py`, tanto a remoção quanto a atualização de um documento não invalidavam `answer_cache` nem `semantic_cache` da empresa, permitindo que respostas antigas continuassem sendo servidas com `origin: "exact_cache"` ou `origin: "semantic_cache"`.

## Opções consideradas

1. **Apagar chunks apenas no endpoint `DELETE /admin/documents/{doc_id}`**: resolve a remoção por API, mas mantém `reindex` não-idempotente caso haja divergência entre `documents` e `chunks`, e não resolve respostas obsoletas em cache.
2. **Invalidar no cache apenas entradas que citam o `doc_id` alterado em `sources`**: reduz invalidações em perguntas de outros temas, mas falha quando um documento novo ou atualizado deveria responder a uma pergunta que antes retornou `"Não encontrei..."` (com `sources: []`) ou quando uma pergunta combinava múltiplos documentos.
3. **Reconciliar `chunks` contra `documents` na própria `reindex(tenant_id)` (removendo órfãos com `NOT EXISTS`) e invalidar `answer_cache` e `semantic_cache` do `tenant_id` sempre que houver documento indexado ou removido**: simples, idempotente, cobre remoção, atualização e inclusão de documentos sem risco de resposta obsoleta.

## Decisão

Adotar a **Opção 3**:

- Em `app/assistant/knowledge.py`, `reindex(tenant_id)` compara os `doc_id` indexados em `chunks` com os atuais em `documents` e executa `DELETE FROM chunks WHERE tenant_id = %s AND NOT EXISTS (SELECT 1 FROM documents d WHERE d.tenant_id = chunks.tenant_id AND d.doc_id = chunks.doc_id)`, registrando os removidos em `summary["removed"]`.
- Quando `summary["indexed"]` ou `summary["removed"]` for não vazio, `reindex(tenant_id)` chama `cache.invalidate_tenant(tenant_id)`, removendo todas as entradas da empresa em `answer_cache` e `semantic_cache` sem afetar os demais tenants.

## Consequências

- **Positivas:** o índice vetorial (`chunks`) e os caches de resposta (`answer_cache`, `semantic_cache`) passam a refletir imediatamente qualquer publicação, alteração ou revogação de documento pelo RH; a operação de `reindex` torna-se totalmente idempotente.
- **Negativas / Trade-offs:** uma atualização de documento esvazia o cache inteiro daquela empresa, provocando um aquecimento inicial nas próximas perguntas daquele tenant (custo amortizado pelo prompt caching do ADR-0003 e pela baixa frequência de mudanças em políticas de RH).
- **Operação:** acompanhar nos logs de `assistant.knowledge` os campos `indexed`, `unchanged` e `removed` de cada reindexação.

## Evidência

- **Incidente coberto:** INC-03.
- **Itens da suíte que comprovam a decisão:**
  - `inc03-revogacao-documento-cache-e-indice`
  - `inc03-atualizacao-documento-invalida-derivados`
- **Verificação manual:** após `DELETE /admin/documents/auxilio-academia`, o retorno inclui `"removed": ["auxilio-academia"]` e `"cache_invalidated"`, a consulta SQL em `chunks` não retorna mais `auxilio-academia`, e tanto a pergunta repetida quanto uma nova formulação deixam de devolver `R$ 80,00`. Após atualizar `home-office` para `R$ 200,00`, a pergunta já feita passa imediatamente a devolver `R$ 200,00`.

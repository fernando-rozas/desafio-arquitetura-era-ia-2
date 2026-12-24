# INC-03: Benefício revogado continua sendo oferecido

- **Incidente original:** [INC-03-politica-revogada.md](../../incidents/INC-03-politica-revogada.md)
- **ADR da correção:** [0002-invalidacao-derivados-reindexacao.md](../adr/0002-invalidacao-derivados-reindexacao.md)
- **Itens da suíte:** `inc03-revogacao-documento-cache-e-indice`, `inc03-atualizacao-documento-invalida-derivados`

## Comandos de reprodução

Partindo de um ambiente limpo:

```bash
# 1. Ana pergunta antes da revogação (popula caches)
curl -s localhost:8000/ask -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Qual o valor do auxílio academia?"}'

# 2. RH da Estrela revoga o documento
curl -s -X DELETE localhost:8000/admin/documents/auxilio-academia \
  -H "Authorization: Bearer tok-rh-estrela"

# 3. Confirma que sumiu da lista de documentos
curl -s localhost:8000/admin/documents -H "Authorization: Bearer tok-rh-estrela"

# 4. Carlos faz a mesma pergunta (atinge o cache)
curl -s localhost:8000/ask -H "Authorization: Bearer tok-carlos" -H "Content-Type: application/json" \
  -d '{"question": "Qual o valor do auxílio academia?"}'

# 5. Ana faz uma pergunta nova com outras palavras (chega ao modelo e lê chunks órfãos)
curl -s localhost:8000/ask -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Como funciona o auxílio academia da empresa?"}'

# 6. Conferência direta no banco de dados
docker compose exec -T postgres psql -U vereda -d vereda \
  -c "SELECT tenant_id, doc_id, count(*) AS chunks FROM chunks WHERE tenant_id='estrela' GROUP BY tenant_id, doc_id ORDER BY doc_id;"
```

## O que foi observado

1. O `DELETE /admin/documents/auxilio-academia` retornou HTTP 200 com `{"doc_id": "auxilio-academia", "reindex": {"indexed": [], "unchanged": ["ferias", "home-office", "plano-saude", "vale-refeicao"]}}` e `GET /admin/documents` deixou de listar `auxilio-academia`.
2. **Carlos** (mesma pergunta) continuou recebendo o benefício revogado via `exact_cache`:
   ```json
   {
     "answer": "O auxílio academia é de R$ 80,00 por mês, pago junto com o salário.",
     "sources": [{"document_id": "auxilio-academia", "title": "Auxílio academia"}],
     "origin": "exact_cache"
   }
   ```
3. **Ana** (nova frase, que não bateu nos caches) também recebeu `"R$ 80,00"` citando `auxilio-academia`, desta vez com `origin: "model"`.
4. A consulta SQL confirmou **2 chunks órfãos** de `auxilio-academia` ainda presentes na tabela `chunks`:
   ```text
    tenant_id |      doc_id      | chunks
   -----------+------------------+--------
    estrela   | auxilio-academia |      2
    estrela   | ferias           |      4
    estrela   | home-office      |      1
    estrela   | plano-saude      |      4
    estrela   | vale-refeicao    |      2
   ```

## Causa raiz no código

Há duas falhas complementares na manutenção de estado derivado:

1. **Chunks órfãos na reindexação — `app/assistant/knowledge.py` (linhas 75-100)**: `reindex(tenant_id)` percorre apenas os registros ainda existentes em `documents` e nunca apaga os registros em `chunks` cujos `doc_id` foram removidos:
   ```python
   def reindex(tenant_id: str) -> dict:
       with db.connect() as conn:
           documents = conn.execute("SELECT doc_id, title, content, content_hash FROM documents WHERE tenant_id = %s",
                                    (tenant_id,)).fetchall()
           indexed = {r[0]: r[1] for r in conn.execute(
               "SELECT DISTINCT doc_id, doc_hash FROM chunks WHERE tenant_id = %s", (tenant_id,)).fetchall()}

       summary = {"indexed": [], "unchanged": []}
       for doc_id, title, content, doc_hash in documents:
           ...
   ```

2. **Ausência de invalidação dos caches de resposta — `app/assistant/main.py` (linhas 104-121)**: tanto `publish_document` quanto `revoke_document` reindexam os chunks mas não invalidam `answer_cache` nem `semantic_cache` da empresa. Por isso, mesmo quando um documento é atualizado ou removido, perguntas já feitas (ou semanticamente próximas) continuam devolvendo a resposta antiga em cache.

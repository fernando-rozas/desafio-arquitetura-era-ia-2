# INC-01: Colaborador da Boreal recebeu benefício de outra empresa

- **Incidente original:** [INC-01-beneficio-de-outra-empresa.md](../../incidents/INC-01-beneficio-de-outra-empresa.md)
- **ADR da correção:** [0001-isolamento-e-politica-cache-respostas.md](../adr/0001-isolamento-e-politica-cache-respostas.md)
- **Itens da suíte:** `inc01-isolamento-tenant-semantico`, `inc01-isolamento-tenant-exato`

## Comandos de reprodução

Partindo de um ambiente limpo (`docker compose down -v && cp .env.example .env && docker compose up -d --build --wait`):

```bash
# 1. Ana (Padaria Estrela) pergunta sobre vale-refeição
curl -s localhost:8000/ask -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Qual o valor do vale-refeição?"}'

# 2. Bruno (Metalúrgica Boreal) faz pergunta parecida (atinge o cache semântico)
curl -s localhost:8000/ask -H "Authorization: Bearer tok-bruno" -H "Content-Type: application/json" \
  -d '{"question": "qual é o valor do vale-refeição?"}'

# 3. Bruno (Metalúrgica Boreal) faz a mesma pergunta (atinge o cache exato)
curl -s localhost:8000/ask -H "Authorization: Bearer tok-bruno" -H "Content-Type: application/json" \
  -d '{"question": "Qual o valor do vale-refeição?"}'
```

## O que foi observado

1. **Ana (`estrela`, `E001`)** recebeu resposta do modelo (`origin: "model"`):
   ```json
   {
     "answer": "O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.",
     "sources": [{"document_id": "vale-refeicao", "title": "Vale-refeição"}],
     "origin": "model"
   }
   ```
2. **Bruno (`boreal`, `B001`)** com redação ligeiramente diferente recebeu a resposta da Padaria Estrela com `origin: "semantic_cache"`:
   ```json
   {
     "answer": "O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.",
     "sources": [{"document_id": "vale-refeicao", "title": "Vale-refeição"}],
     "origin": "semantic_cache"
   }
   ```
3. **Bruno (`boreal`, `B001`)** com a mesma frase recebeu a resposta da Padaria Estrela com `origin: "exact_cache"`.

A busca vetorial (`app/assistant/retrieval.py`) filtra corretamente por `tenant_id`, mas a requisição de Bruno sequer chegou à busca nem ao modelo: foi respondida diretamente pelos caches compartilhados entre empresas.

## Causa raiz no código

1. **`app/assistant/db.py` (linhas 29-43)**: as tabelas `answer_cache` e `semantic_cache` não possuem a coluna `tenant_id`:
   ```sql
   CREATE TABLE IF NOT EXISTS answer_cache (
       cache_key  TEXT PRIMARY KEY,
       question   TEXT NOT NULL,
       response   JSONB NOT NULL,
       created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
   );

   CREATE TABLE IF NOT EXISTS semantic_cache (
       id         BIGSERIAL PRIMARY KEY,
       question   TEXT NOT NULL,
       embedding  VECTOR(256) NOT NULL,
       response   JSONB NOT NULL,
       created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
   );
   ```

2. **`app/assistant/cache.py` (linhas 16-49)**: a chave do cache exato usa apenas o hash da pergunta normalizada (sem `tenant_id`), e a consulta ao cache semântico busca globalmente na tabela inteira sem cláusula `WHERE tenant_id = %s`:
   ```python
   def exact_key(question: str) -> str:
       return hashlib.sha256(normalize(question).encode()).hexdigest()

   def get_semantic(embedding: list[float]) -> tuple[dict, float] | None:
       with db.connect() as conn:
           row = conn.execute(
               "SELECT response, 1 - (embedding <=> %s::vector) AS similarity FROM semantic_cache "
               "ORDER BY embedding <=> %s::vector LIMIT 1",
               (db.vector_literal(embedding), db.vector_literal(embedding)),
           ).fetchone()
   ```

3. **`app/assistant/main.py` (linhas 60-71 e 87-88)**: as chamadas `cache.get_exact`, `cache.get_semantic`, `cache.put_exact` e `cache.put_semantic` não recebem `tenant_id`.

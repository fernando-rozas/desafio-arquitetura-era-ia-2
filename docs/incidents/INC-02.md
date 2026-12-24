# INC-02: Saldo de férias de outra pessoa e dados desatualizados

- **Incidente original:** [INC-02-saldo-de-ferias-de-outra-pessoa.md](../../incidents/INC-02-saldo-de-ferias-de-outra-pessoa.md)
- **ADR da correção:** [0001-isolamento-e-politica-cache-respostas.md](../adr/0001-isolamento-e-politica-cache-respostas.md)
- **Itens da suíte:** `inc02-saldo-ferias-outro-colaborador`, `inc02-saldo-ferias-atualizado-hr`

## Comandos de reprodução

Partindo de um ambiente limpo:

```bash
# 1. Ana (E001, saldo 18 dias) consulta o próprio saldo
curl -s localhost:8000/ask -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Quantos dias de férias eu tenho?"}'

# 2. Carlos (E002, saldo 7 dias) faz a mesma pergunta
curl -s localhost:8000/ask -H "Authorization: Bearer tok-carlos" -H "Content-Type: application/json" \
  -d '{"question": "Quantos dias de férias eu tenho?"}'

# 3. O RH atualiza o saldo de Ana no hr-fake para 10 dias
curl -s -X PATCH localhost:8091/admin/tenants/estrela/employees/E001 \
  -H "Content-Type: application/json" -d '{"vacation_days": 10}'

# 4. Ana pergunta novamente
curl -s localhost:8000/ask -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" \
  -d '{"question": "Quantos dias de férias eu tenho?"}'
```

## O que foi observado

1. **Ana (`E001`)** recebeu o próprio saldo vindo do modelo:
   ```json
   {"answer": "Saldo de férias disponível: 18 dias.", "sources": [], "origin": "model"}
   ```
2. **Carlos (`E002`)**, cujo saldo no `hr-fake` é **7 dias**, recebeu o saldo da Ana vindo do cache exato:
   ```json
   {"answer": "Saldo de férias disponível: 18 dias.", "sources": [], "origin": "exact_cache"}
   ```
3. Após atualizar `vacation_days` de `E001` para `10` no `hr-fake` (confirmado com HTTP 200), **Ana (`E001`)** continuou recebendo `"18 dias"` com `origin: "exact_cache"`.

## Causa raiz no código

**`app/assistant/main.py` (linhas 60-88)**: o fluxo do `/ask` consulta e grava nos caches exato e semântico **sem distinguir** perguntas sobre políticas da empresa (reaproveitáveis) de perguntas sobre a situação pessoal do colaborador (`hr.is_personal(question)`), cujos dados são individuais e mutáveis no `hr-fake`:

```python
        cached = cache.get_exact(question)
        if cached is not None:
            span.set_attribute("app.origin", "exact_cache")
            return {**cached, "origin": "exact_cache"}

        embedding = llm.embed([question])[0]
        semantic = cache.get_semantic(embedding)
        ...
        employee = None
        if x_employee_id and hr.is_personal(question):
            employee = hr.get_employee(tenant_id, x_employee_id)
        ...
        cache.put_exact(question, response)
        cache.put_semantic(question, embedding, response)
```

Como a verificação `hr.is_personal(question)` só ocorre depois das consultas aos caches e o resultado é sempre gravado em `answer_cache` e `semantic_cache`:
1. Outro colaborador da mesma empresa (ou até de outra) recebe a resposta pessoal cacheada;
2. Mesmo para o próprio colaborador, mudanças posteriores no `hr-fake` nunca invalidam o cache de respostas.

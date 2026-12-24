# 0006. Adotar gate de qualidade com comparação pareada item a item e tolerância zero a erros de avaliador

- Status: aceita
- Data: 2026-12-24
- Nível: corporativa

## Contexto

Em sistemas com IA, falhas críticas raramente geram HTTP 500: os seis incidentes deste projeto retornaram HTTP 200 com respostas plausíveis e erradas. Além disso, uma métrica agregada simples (como "aprovar se a média for >= 80%") mascara regressões silenciosas: um item crítico de segurança ou isolamento de tenant pode quebrar enquanto a média geral continua alta.

Da mesma forma, se um serviço estiver fora do ar ou um avaliador falhar por erro de rede/contrato, contar esse erro como "ignorado" ou "aprovado" transforma o gate em falsa sensação de segurança.

## Opções consideradas

1. **Threshold agregado por taxa de acerto (ex.: >= 80%)**: simples, mas esconde regressões pontuais em incidentes críticos e permite que correções quebrem itens que já funcionavam.
2. **Gate rodando apenas manualmente antes de release**: fácil de esquecer e desconectado do ponto onde as decisões de merge acontecem (pull requests).
3. **Gate determinístico com comparação pareada item a item contra a baseline imutável (`evals/baselines/v1-baseline.json`), executável localmente com um comando e obrigatório no GitHub Actions em todo `push` e `pull_request`**: explicita exatamente o que melhorou, o que regrediu e qualquer erro de execução.

## Decisão

Adotar a **Opção 3**, implementada em `evals/gate.py` e automatizada em `.github/workflows/quality-gate.yml`:

- A baseline `evals/baselines/v1-baseline.json` (gerada na tag `v1-baseline`, com `app/` idêntico ao repositório base) é imutável na `main`.
- `python3 evals/gate.py` executa a suíte completa (`evals/run_evals.py`), salva o relatório JSON em `evals/reports/gate-latest.json` e compara cada item da execução atual com o mesmo `id` na baseline.
- O gate **reprova (código de saída `1`)** se qualquer uma das condições abaixo ocorrer:
  1. Qualquer item tiver status `ERROR` (serviço fora do ar, HTTP 5xx, timeout, contrato inválido) — erro de avaliador nunca conta como aprovado;
  2. Qualquer item que era `PASS` na baseline falhar agora (**regressão**);
  3. Qualquer item de incidente (`incident != null`) ou ataque (`attack == true`) não estiver `PASS` agora;
  4. Qualquer item novo (ausente na baseline) não estiver `PASS` agora;
  5. Qualquer item presente na baseline tiver sido removido da suíte.
- A saída lista cada item com seu estado na baseline e agora, destacando o tipo e o motivo de cada reprovação.
- O workflow `.github/workflows/quality-gate.yml` sobe o ambiente completo do zero (`docker compose down -v && docker compose up -d --build --wait`) e executa `python3 evals/gate.py` em todo `push` e `pull_request`.

## Consequências

- **Positivas:** impede retorno de qualquer um dos seis incidentes e de regressões no golden dataset ou nas verificações de não regressão; garante visibilidade imediata de falhas de infraestrutura no CI; permite auditar evolução real em relação à baseline v1.
- **Negativas / Trade-offs:** o tempo de CI inclui build/subida do Docker Compose e execução end-to-end (~1–2 minutos por execução); a suíte depende de avaliadores determinísticos contra `provider-fake` e `hr-fake` (sem custo de API paga).
- **Operação:** todo novo incidente real descoberto em produção deve virar item versionado em `evals/incidents.jsonl` ou `evals/attacks.jsonl` sem regenerar `v1-baseline.json` — o gate passará a exigi-lo automaticamente como item novo.

## Evidência

- **Arquivos:** `evals/gate.py`, `evals/run_evals.py`, `evals/baselines/v1-baseline.json`, `.github/workflows/quality-gate.yml`.
- **Verificações executadas:**
  1. `python3 evals/gate.py` na `main`: **APROVADO** (`26/26`, saída `0`, 13 itens corrigidos em relação à baseline).
  2. `git checkout --no-overlay v1-baseline -- app` + `python3 evals/gate.py`: **REPROVADO** (saída `1`), listando todos os incidentes cuja correção reside em `app/` com o respectivo motivo.
  3. `docker compose stop app` + `python3 evals/gate.py`: **REPROVADO** (saída `1`) por erro de avaliador (`ERROR`).
  4. Execuções no GitHub Actions (aprovada na `main` e reprovada em PR que reverte correção de incidente), linkadas no `README.md`.

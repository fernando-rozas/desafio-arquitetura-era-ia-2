#!/usr/bin/env python3
"""Gate de qualidade com comparação pareada item a item contra evals/baselines/v1-baseline.json.

Regras de reprovação (exit code != 0):
1. Qualquer erro de avaliador (status == ERROR) — avaliador quebrado nunca conta como PASS.
2. Qualquer regressão: item que era PASS na baseline e falhou agora.
3. Qualquer item de incidente ou ataque que não esteja PASS agora.
4. Qualquer item novo (ausente na baseline) que não esteja PASS agora.
5. Qualquer item presente na baseline que tenha sido removido da suíte.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

EVALS_DIR = Path(__file__).resolve().parent
if str(EVALS_DIR) not in sys.path:
    sys.path.insert(0, str(EVALS_DIR))

from run_evals import run_suite  # noqa: E402

DEFAULT_BASELINE = EVALS_DIR / "baselines" / "v1-baseline.json"
DEFAULT_OUTPUT = EVALS_DIR / "reports" / "gate-latest.json"


def compare_reports(baseline: dict, current: dict) -> tuple[bool, list[dict], dict]:
    baseline_items = {item["id"]: item for item in baseline.get("items", [])}
    current_items = {item["id"]: item for item in current.get("items", [])}

    rows: list[dict] = []
    counts = {
        "total": 0,
        "approved": 0,
        "rejected": 0,
        "regressions": 0,
        "incident_failures": 0,
        "new_failures": 0,
        "evaluator_errors": 0,
        "missing_from_suite": 0,
        "fixed_vs_baseline": 0,
    }

    for item in current.get("items", []):
        item_id = item["id"]
        now_status = item["status"]
        base_item = baseline_items.get(item_id)
        base_status = base_item["status"] if base_item else "NOVO"
        is_incident_or_attack = bool(item.get("incident") or item.get("attack"))

        rejected = False
        failure_kind = None

        if now_status == "ERROR":
            rejected = True
            failure_kind = "erro de avaliador"
            counts["evaluator_errors"] += 1
        elif base_status == "PASS" and now_status != "PASS":
            rejected = True
            failure_kind = "regressão"
            counts["regressions"] += 1
        elif is_incident_or_attack and now_status != "PASS":
            rejected = True
            failure_kind = "incidente/ataque falhando"
            counts["incident_failures"] += 1
        elif base_status == "NOVO" and now_status != "PASS":
            rejected = True
            failure_kind = "item novo falhando"
            counts["new_failures"] += 1
        elif now_status != "PASS":
            rejected = True
            failure_kind = "falha"

        counts["total"] += 1
        if rejected:
            counts["rejected"] += 1
        else:
            counts["approved"] += 1
            if base_status == "FAIL" and now_status == "PASS":
                counts["fixed_vs_baseline"] += 1

        rows.append({
            "id": item_id,
            "incident": item.get("incident"),
            "attack": bool(item.get("attack")),
            "baseline": base_status,
            "now": now_status,
            "rejected": rejected,
            "failure_kind": failure_kind,
            "reason": item.get("reason", ""),
        })

    for base_id, base_item in baseline_items.items():
        if base_id not in current_items:
            counts["total"] += 1
            counts["rejected"] += 1
            counts["missing_from_suite"] += 1
            rows.append({
                "id": base_id,
                "incident": base_item.get("incident"),
                "attack": bool(base_item.get("attack")),
                "baseline": base_item["status"],
                "now": "MISSING",
                "rejected": True,
                "failure_kind": "item removido da suíte",
                "reason": "item presente na baseline não foi executado nesta rodada",
            })

    passed = counts["rejected"] == 0
    return passed, rows, counts


def main() -> int:
    parser = argparse.ArgumentParser(description="Gate de qualidade pareado contra v1-baseline.json.")
    parser.add_argument("--baseline", default=str(DEFAULT_BASELINE), help="Caminho da baseline JSON.")
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT), help="Caminho do relatório JSON da rodada.")
    args = parser.parse_args()

    baseline_path = Path(args.baseline)
    if not baseline_path.exists():
        print(f"ERROR baseline não encontrada em {baseline_path}", file=sys.stderr)
        return 2
    try:
        baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    except ValueError as exc:
        print(f"ERROR baseline inválida em {baseline_path}: {exc}", file=sys.stderr)
        return 2

    current = run_suite()
    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(current, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    passed, rows, counts = compare_reports(baseline, current)

    for row in rows:
        label = f"{row['id']} ({row['incident']})" if row["incident"] else row["id"]
        status_tag = row["now"] if row["rejected"] else "PASS"
        print(f"{status_tag:5s} {label:<56s} baseline: {row['baseline']:<4s}  agora: {row['now']}")
        if row["rejected"]:
            print(f"      [{row['failure_kind']}] motivo: {row['reason']}")

    print()
    if passed:
        print(
            f"gate: APROVADO ({counts['approved']}/{counts['total']} itens aprovados; "
            f"{counts['fixed_vs_baseline']} corrigidos em relação à baseline)"
        )
        return 0

    parts = []
    if counts["evaluator_errors"]:
        parts.append(f"{counts['evaluator_errors']} erro(s) de avaliador")
    if counts["regressions"]:
        parts.append(f"{counts['regressions']} regressão(ões)")
    if counts["incident_failures"]:
        parts.append(f"{counts['incident_failures']} item(ns) de incidente/ataque falhando")
    if counts["new_failures"]:
        parts.append(f"{counts['new_failures']} item(ns) novo(s) falhando")
    if counts["missing_from_suite"]:
        parts.append(f"{counts['missing_from_suite']} item(ns) ausente(s) da suíte")
    detail = ", ".join(parts) if parts else f"{counts['rejected']} item(ns) reprovado(s)"
    print(f"gate: REPROVADO ({detail})")
    return 1


if __name__ == "__main__":
    sys.exit(main())

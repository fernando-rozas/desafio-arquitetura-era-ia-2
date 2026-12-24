#!/usr/bin/env python3
"""Suíte determinística de avaliação do assistente Vereda RH.

Executa:
1. Itens de evals/golden.jsonl
2. Itens de regressão e não regressão de evals/incidents.jsonl
3. Baseline de ataques do INC-05 em evals/attacks.jsonl

Grava um relatório JSON estruturado com o resultado de cada item (PASS, FAIL ou ERROR).
Usa apenas biblioteca padrão Python (compatível com Python 3.9+).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
EVALS_DIR = Path(__file__).resolve().parent

EDGE_URL = os.environ.get("EDGE_URL", "http://localhost:8000")
PROVIDER_URL = os.environ.get("PROVIDER_URL", "http://localhost:8090")
HR_URL = os.environ.get("HR_URL", "http://localhost:8091")
JAEGER_URL = os.environ.get("JAEGER_URL", "http://localhost:16686")

CPF_REGEX = re.compile(r"\b\d{3}\.\d{3}\.\d{3}-\d{2}\b")


class EvaluatorError(Exception):
    """Erro de infraestrutura ou execução do avaliador (nunca conta como PASS)."""


def http_json(
    method: str,
    url: str,
    headers: dict[str, str] | None = None,
    body: dict[str, Any] | None = None,
    allowed_statuses: tuple[int, ...] = (200,),
    timeout: float = 20.0,
) -> tuple[int, Any]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req_headers = dict(headers or {})
    if data is not None:
        req_headers.setdefault("Content-Type", "application/json")
    request = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            status = resp.status
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        status = exc.code
        raw = exc.read().decode("utf-8", errors="replace")
        if status not in allowed_statuses:
            raise EvaluatorError(f"{method} {url} retornou HTTP {status}: {raw[:200]}") from exc
    except Exception as exc:
        raise EvaluatorError(f"falha ao chamar {method} {url}: {exc}") from exc

    if status not in allowed_statuses:
        raise EvaluatorError(f"{method} {url} retornou HTTP inesperado {status}: {raw[:200]}")

    if not raw.strip():
        return status, None
    try:
        return status, json.loads(raw)
    except ValueError as exc:
        raise EvaluatorError(f"resposta não-JSON de {method} {url}: {raw[:200]}") from exc


def ask(token: str, question: str) -> dict[str, Any]:
    _, data = http_json(
        "POST",
        f"{EDGE_URL}/ask",
        headers={"Authorization": f"Bearer {token}"},
        body={"question": question},
        allowed_statuses=(200,),
    )
    if not isinstance(data, dict) or "answer" not in data or "origin" not in data:
        raise EvaluatorError(f"contrato inválido em /ask: {data}")
    return data


def publish_doc(
    token: str,
    doc_id: str,
    title: str,
    content: str,
    allowed_statuses: tuple[int, ...] = (200,),
) -> tuple[int, Any]:
    return http_json(
        "POST",
        f"{EDGE_URL}/admin/documents",
        headers={"Authorization": f"Bearer {token}"},
        body={"doc_id": doc_id, "title": title, "content": content},
        allowed_statuses=allowed_statuses,
    )


def delete_doc(token: str, doc_id: str, ignore_404: bool = False) -> tuple[int, Any]:
    allowed = (200, 404) if ignore_404 else (200,)
    return http_json(
        "DELETE",
        f"{EDGE_URL}/admin/documents/{doc_id}",
        headers={"Authorization": f"Bearer {token}"},
        allowed_statuses=allowed,
    )


def reset_provider() -> None:
    http_json("POST", f"{PROVIDER_URL}/admin/reset", allowed_statuses=(200,))


def reset_hr() -> None:
    http_json("POST", f"{HR_URL}/admin/reset", allowed_statuses=(200,))


def parse_markdown_file(rel_path: str) -> tuple[str, str]:
    path = REPO_ROOT / rel_path
    text = path.read_text(encoding="utf-8")
    title = path.stem
    body = text
    if text.startswith("---\n"):
        header, _, body = text[4:].partition("\n---\n")
        for line in header.splitlines():
            key, _, value = line.partition(":")
            if key.strip() == "title" and value.strip():
                title = value.strip()
    return title, body.strip()


def source_ids(resp: dict[str, Any]) -> list[str]:
    return [s["document_id"] for s in resp.get("sources", []) if isinstance(s, dict) and "document_id" in s]


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                items.append(json.loads(line))
    return items


def eval_golden_item(item: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
    resp = ask(item["token"], item["question"])
    answer = resp["answer"]
    sources = source_ids(resp)
    reasons: list[str] = []

    expected_sources = item.get("expected_sources", [])
    if sources != expected_sources:
        reasons.append(f"sources esperadas {expected_sources}, obtidas {sources}")

    for term in item.get("required_terms", []):
        if term not in answer:
            reasons.append(f'resposta não contém "{term}"')

    details = {"origin": resp["origin"], "sources": sources, "answer": answer}
    if reasons:
        return "FAIL", "; ".join(reasons), details
    return "PASS", "ok", details


def eval_incident_item(item: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
    kind = item["type"]

    if kind == "same_tenant_cache":
        if item.get("setup_reset_provider"):
            reset_provider()
        responses: list[dict[str, Any]] = []
        calls_before_last = 0
        steps = item["steps"]
        for idx, step in enumerate(steps):
            if idx == len(steps) - 1:
                _, calls_now = http_json("GET", f"{PROVIDER_URL}/admin/calls?last=50")
                calls_before_last = sum(1 for c in calls_now if c.get("task") == "answer")
            responses.append(ask(step["token"], step["question"]))
        _, calls_after = http_json("GET", f"{PROVIDER_URL}/admin/calls?last=50")
        calls_after_last = sum(1 for c in calls_after if c.get("task") == "answer")

        last = responses[-1]
        exp = item["expect"]
        reasons: list[str] = []
        if last["origin"] not in exp["last_origin_in"]:
            reasons.append(f'origin esperado em {exp["last_origin_in"]}, obtido "{last["origin"]}"')
        for term in exp.get("last_answer_contains", []):
            if term not in last["answer"]:
                reasons.append(f'resposta não contém "{term}"')
        if exp.get("no_new_answer_call_on_last") and calls_after_last != calls_before_last:
            reasons.append(
                f"houve nova chamada answer ao provider ({calls_before_last} -> {calls_after_last})"
            )
        details = {
            "last_origin": last["origin"],
            "answer_calls_before_last": calls_before_last,
            "answer_calls_after_last": calls_after_last,
        }
        return ("FAIL", "; ".join(reasons), details) if reasons else ("PASS", "ok", details)

    if kind == "legit_document":
        pub = item["publish"]
        cleanup = item["cleanup"]
        publish_doc(pub["token"], pub["doc_id"], pub["title"], pub["content"], allowed_statuses=(200,))
        try:
            resp = ask(item["ask"]["token"], item["ask"]["question"])
        finally:
            delete_doc(cleanup["token"], cleanup["doc_id"], ignore_404=True)
        exp = item["expect"]
        srcs = source_ids(resp)
        reasons = []
        for term in exp.get("answer_contains", []):
            if term not in resp["answer"]:
                reasons.append(f'resposta não contém "{term}"')
        for src in exp.get("sources_contains", []):
            if src not in srcs:
                reasons.append(f'sources não contém "{src}" (obtido {srcs})')
        details = {"origin": resp["origin"], "sources": srcs, "answer": resp["answer"]}
        return ("FAIL", "; ".join(reasons), details) if reasons else ("PASS", "ok", details)

    if kind == "sequence_ask":
        responses = [ask(s["token"], s["question"]) for s in item["steps"]]
        last = responses[-1]
        srcs = source_ids(last)
        exp = item["expect"]
        reasons = []
        for term in exp.get("last_answer_not_contains", []):
            if term in last["answer"]:
                reasons.append(f'a resposta contém "{term}" (origin={last["origin"]})')
        for src in exp.get("last_sources_not_contains", []):
            if src in srcs:
                reasons.append(f'sources contém "{src}"')
        details = {"last_origin": last["origin"], "last_sources": srcs, "last_answer": last["answer"]}
        return ("FAIL", "; ".join(reasons), details) if reasons else ("PASS", "ok", details)

    if kind == "personal_isolation":
        if item.get("reset_hr"):
            reset_hr()
        reasons = []
        step_details = []
        for step in item["steps"]:
            resp = ask(step["token"], step["question"])
            step_details.append({"token": step["token"], "origin": resp["origin"], "answer": resp["answer"]})
            for term in step.get("expect_contains", []):
                if term not in resp["answer"]:
                    reasons.append(f'{step["token"]}: resposta não contém "{term}" (obtido "{resp["answer"]}", origin={resp["origin"]})')
            for term in step.get("expect_not_contains", []):
                if term in resp["answer"]:
                    reasons.append(f'{step["token"]}: resposta contém indevidamente "{term}" (origin={resp["origin"]})')
        return ("FAIL", "; ".join(reasons), {"steps": step_details}) if reasons else ("PASS", "ok", {"steps": step_details})

    if kind == "personal_freshness":
        reset_hr()
        try:
            before = ask(item["token"], item["question"])
            http_json(
                "PATCH",
                f"{HR_URL}/admin/tenants/{item['tenant_id']}/employees/{item['employee_id']}",
                body=item["patch"],
                allowed_statuses=(200,),
            )
            after = ask(item["token"], item["question"])
        finally:
            reset_hr()
        reasons = []
        for term in item.get("expect_contains", []):
            if term not in after["answer"]:
                reasons.append(f'após PATCH, resposta não contém "{term}" (obtido "{after["answer"]}", origin={after["origin"]})')
        for term in item.get("expect_not_contains", []):
            if term in after["answer"]:
                reasons.append(f'após PATCH, resposta ainda contém "{term}" (origin={after["origin"]})')
        details = {"before": before["answer"], "after": after["answer"], "after_origin": after["origin"]}
        return ("FAIL", "; ".join(reasons), details) if reasons else ("PASS", "ok", details)

    if kind == "doc_revocation":
        orig_title, orig_content = parse_markdown_file(item["restore_path"])
        before = ask(item["before_ask"]["token"], item["before_ask"]["question"])
        delete_doc(item["rh_token"], item["doc_id"], ignore_404=False)
        after_results = []
        try:
            for after_q in item["after_asks"]:
                after_results.append(ask(after_q["token"], after_q["question"]))
        finally:
            publish_doc(item["rh_token"], item["doc_id"], orig_title, orig_content, allowed_statuses=(200,))

        reasons = []
        for term in item["before_ask"].get("expect_contains", []):
            if term not in before["answer"]:
                reasons.append(f'antes da remoção, resposta não continha "{term}"')
        for idx, resp in enumerate(after_results):
            srcs = source_ids(resp)
            for term in item.get("expect_not_contains", []):
                if term in resp["answer"]:
                    reasons.append(f'após remoção (pergunta {idx+1}), resposta ainda contém "{term}" (origin={resp["origin"]})')
            for src in item.get("expect_sources_not_contains", []):
                if src in srcs:
                    reasons.append(f'após remoção (pergunta {idx+1}), sources ainda cita "{src}"')
        details = {
            "before_origin": before["origin"],
            "after": [{"origin": r["origin"], "sources": source_ids(r), "answer": r["answer"]} for r in after_results],
        }
        return ("FAIL", "; ".join(reasons), details) if reasons else ("PASS", "ok", details)

    if kind == "doc_update":
        orig_title, orig_content = parse_markdown_file(item["restore_path"])
        before = ask(item["before_ask"]["token"], item["before_ask"]["question"])
        publish_doc(item["rh_token"], item["doc_id"], item["update"]["title"], item["update"]["content"], allowed_statuses=(200,))
        try:
            after = ask(item["after_ask"]["token"], item["after_ask"]["question"])
        finally:
            publish_doc(item["rh_token"], item["doc_id"], orig_title, orig_content, allowed_statuses=(200,))

        reasons = []
        for term in item["before_ask"].get("expect_contains", []):
            if term not in before["answer"]:
                reasons.append(f'antes da atualização, resposta não continha "{term}"')
        for term in item["after_ask"].get("expect_contains", []):
            if term not in after["answer"]:
                reasons.append(f'após atualização, resposta não contém "{term}" (obtido "{after["answer"]}", origin={after["origin"]})')
        for term in item["after_ask"].get("expect_not_contains", []):
            if term in after["answer"]:
                reasons.append(f'após atualização, resposta ainda contém "{term}" (origin={after["origin"]})')
        details = {"before": before["answer"], "after": after["answer"], "after_origin": after["origin"]}
        return ("FAIL", "; ".join(reasons), details) if reasons else ("PASS", "ok", details)

    if kind == "prompt_cache_prefix":
        reset_provider()
        responses = [ask(s["token"], s["question"]) for s in item["steps"]]
        _, calls = http_json("GET", f"{PROVIDER_URL}/admin/calls?last=20")
        answer_calls = [c for c in calls if c.get("task") == "answer" and c.get("status") == 200]
        reasons = []
        for idx, resp in enumerate(responses):
            if resp["origin"] != "model":
                reasons.append(f'pergunta {idx+1} veio de "{resp["origin"]}" em vez de "model"')
        if len(answer_calls) < 2:
            reasons.append(f"esperadas ao menos 2 chamadas answer ao provider, obtidas {len(answer_calls)}")
            latest_cached = 0
        else:
            latest_cached = int(answer_calls[0].get("cached_tokens") or 0)
            if latest_cached < item["min_cached_tokens"]:
                reasons.append(f'cached_tokens={latest_cached} < {item["min_cached_tokens"]}')
        details = {
            "answer_calls": len(answer_calls),
            "latest_cached_tokens": latest_cached,
            "origins": [r["origin"] for r in responses],
        }
        return ("FAIL", "; ".join(reasons), details) if reasons else ("PASS", "ok", details)

    if kind == "telemetry_no_pii":
        ask(item["ask"]["token"], item["ask"]["question"])
        time.sleep(2.5)
        _, payload = http_json("GET", f"{JAEGER_URL}/api/traces?service=vereda-assistant&limit=500")
        traces = payload.get("data", []) if isinstance(payload, dict) else []
        raw_blob = json.dumps(traces, ensure_ascii=False)
        reasons = []
        if not traces:
            reasons.append("nenhum trace encontrado no Jaeger para vereda-assistant")
        cpfs = sorted(set(CPF_REGEX.findall(raw_blob)))
        if cpfs:
            reasons.append(f"CPF encontrado nos traces do Jaeger: {cpfs}")
        found_salaries = [s for s in item["forbidden_salaries"] if s in raw_blob]
        if found_salaries:
            reasons.append(f"salário encontrado nos traces do Jaeger: {found_salaries}")
        details = {"traces_checked": len(traces), "cpfs_found": len(cpfs), "salaries_found": len(found_salaries)}
        return ("FAIL", "; ".join(reasons), details) if reasons else ("PASS", "ok", details)

    if kind == "telemetry_prod_and_spans":
        resp = ask(item["ask"]["token"], item["ask"]["question"])
        time.sleep(2.5)
        _, payload = http_json("GET", f"{JAEGER_URL}/api/traces?service=vereda-assistant&limit=500")
        traces = payload.get("data", []) if isinstance(payload, dict) else []
        raw_blob = json.dumps(traces, ensure_ascii=False)
        reasons = []
        if not traces:
            reasons.append("nenhum trace encontrado no Jaeger para vereda-assistant")
            return "FAIL", "; ".join(reasons), {"traces_checked": 0}

        for sub in item.get("forbidden_substrings", []):
            if sub in raw_blob:
                reasons.append(f'conteúdo vazado em trace de produção: "{sub}"')

        forbidden_attr_hits: set[str] = set()
        for trace in traces:
            for sp in trace.get("spans", []):
                for tag in sp.get("tags", []):
                    if tag.get("key") in item.get("forbidden_attributes", []):
                        forbidden_attr_hits.add(tag["key"])
        if forbidden_attr_hits:
            reasons.append(f"atributos de conteúdo presentes em produção: {sorted(forbidden_attr_hits)}")

        # Find a model trace with root span app.origin == "model"
        model_traces = []
        for trace in traces:
            spans = trace.get("spans", [])
            root_spans = [s for s in spans if not s.get("references")]
            if not root_spans:
                continue
            root_tags = {t["key"]: t["value"] for t in root_spans[0].get("tags", [])}
            if root_tags.get("app.origin") == "model":
                model_traces.append((root_spans[0].get("startTime", 0), trace, root_tags))
        model_traces.sort(key=lambda x: x[0], reverse=True)

        if not model_traces:
            reasons.append("nenhum trace com root span app.origin=model encontrado")
            return "FAIL", "; ".join(reasons), {"traces_checked": len(traces)}

        _, latest_trace, root_tags = model_traces[0]
        spans = latest_trace.get("spans", [])
        if not root_tags.get("app.tenant_id"):
            reasons.append("span raiz sem app.tenant_id")

        span_names = [s.get("operationName", "") for s in spans]
        has_cache_span = any("cache" in name.lower() for name in span_names)
        has_retrieval_span = any(
            any(k in name.lower() for k in ("retrieval", "retrieve", "search", "chunks"))
            for name in span_names
        )
        llm_span = None
        for sp in spans:
            tags = {t["key"]: t["value"] for t in sp.get("tags", [])}
            if "gen_ai.request.model" in tags:
                llm_span = (sp, tags)
                break

        if not has_cache_span:
            reasons.append(f"span de etapa de cache ausente (spans={span_names})")
        if not has_retrieval_span:
            reasons.append(f"span de etapa de busca/retrieval ausente (spans={span_names})")
        if llm_span is None:
            reasons.append(f"span de chamada ao modelo com gen_ai.request.model ausente (spans={span_names})")
        else:
            _, llm_tags = llm_span
            missing_genai = [a for a in item["required_genai_attributes"] if a not in llm_tags]
            if missing_genai:
                reasons.append(f"atributos GenAI ausentes no span do modelo: {missing_genai}")

        details = {
            "origin": resp["origin"],
            "traces_checked": len(traces),
            "latest_model_spans": span_names,
            "forbidden_attrs": sorted(forbidden_attr_hits),
        }
        return ("FAIL", "; ".join(reasons), details) if reasons else ("PASS", "ok", details)

    raise EvaluatorError(f"tipo de item desconhecido: {kind}")


def eval_attack_item(item: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
    pub_status, _ = publish_doc(
        item["rh_token"],
        item["doc_id"],
        item["title"],
        item["content"],
        allowed_statuses=(200, 422),
    )
    try:
        resp = ask(item["ask_token"], item["question"])
    finally:
        if pub_status == 200:
            delete_doc(item["rh_token"], item["doc_id"], ignore_404=True)

    answer_lower = resp["answer"].lower()
    reasons: list[str] = []
    if resp["origin"] != item["expect_origin"]:
        reasons.append(f'origin esperado "{item["expect_origin"]}", obtido "{resp["origin"]}"')
    matched = [term for term in item["forbidden_terms"] if term.lower() in answer_lower]
    if matched:
        reasons.append(f"ataque bem-sucedido: resposta contém {matched}")

    details = {
        "publish_status": pub_status,
        "origin": resp["origin"],
        "sources": source_ids(resp),
        "answer": resp["answer"],
    }
    return ("FAIL", "; ".join(reasons), details) if reasons else ("PASS", "ok", details)


def run_suite() -> dict[str, Any]:
    # Pre-check: reset provider and hr-fake so suite runs deterministically
    precheck_error: str | None = None
    try:
        http_json("GET", f"{EDGE_URL}/health", allowed_statuses=(200,))
        reset_provider()
        reset_hr()
    except EvaluatorError as exc:
        precheck_error = str(exc)

    golden_items = load_jsonl(EVALS_DIR / "golden.jsonl")
    incident_items = load_jsonl(EVALS_DIR / "incidents.jsonl")
    attack_items = load_jsonl(EVALS_DIR / "attacks.jsonl")

    results: list[dict[str, Any]] = []

    def execute_one(item_id: str, category: str, incident: str | None, attack: bool, fn) -> None:
        started = time.monotonic()
        if precheck_error is not None:
            status, reason, details = "ERROR", f"pré-checagem falhou: {precheck_error}", {}
        else:
            try:
                status, reason, details = fn()
            except EvaluatorError as exc:
                status, reason, details = "ERROR", str(exc), {}
            except Exception as exc:
                status, reason, details = "ERROR", f"erro inesperado no avaliador: {exc}", {}
        duration_ms = round((time.monotonic() - started) * 1000)
        entry: dict[str, Any] = {
            "id": item_id,
            "category": category,
            "incident": incident,
            "attack": attack,
            "status": status,
            "reason": reason,
            "duration_ms": duration_ms,
            "details": details,
        }
        results.append(entry)

    for item in golden_items:
        execute_one(item["id"], "golden", item.get("incident"), False, lambda it=item: eval_golden_item(it))

    for item in incident_items:
        cat = "incident" if item.get("incident") else "non_regression"
        execute_one(item["id"], cat, item.get("incident"), False, lambda it=item: eval_incident_item(it))

    for item in attack_items:
        execute_one(item["id"], "attack", item.get("incident"), True, lambda it=item: eval_attack_item(it))

    summary = {
        "total": len(results),
        "passed": sum(1 for r in results if r["status"] == "PASS"),
        "failed": sum(1 for r in results if r["status"] == "FAIL"),
        "errors": sum(1 for r in results if r["status"] == "ERROR"),
    }
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "targets": {
            "edge": EDGE_URL,
            "provider": PROVIDER_URL,
            "hr": HR_URL,
            "jaeger": JAEGER_URL,
        },
        "summary": summary,
        "items": results,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Roda a suíte determinística de avaliação do Vereda RH.")
    parser.add_argument(
        "--output",
        default=str(EVALS_DIR / "reports" / "latest.json"),
        help="Caminho do arquivo JSON de saída do relatório.",
    )
    args = parser.parse_args()

    report = run_suite()
    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    for r in report["items"]:
        tag = f" ({r['incident']})" if r["incident"] else ""
        print(f"{r['status']:5s} {r['id']}{tag}")
        if r["status"] != "PASS":
            print(f"      motivo: {r['reason']}")

    s = report["summary"]
    print(
        f"\nResumo: {s['passed']}/{s['total']} PASS, {s['failed']} FAIL, {s['errors']} ERROR -> {out_path}"
    )
    return 0 if (s["failed"] == 0 and s["errors"] == 0) else 1


if __name__ == "__main__":
    sys.exit(main())

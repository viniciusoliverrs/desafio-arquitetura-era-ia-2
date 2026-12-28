#!/usr/bin/env python3
"""Suíte determinística de avaliação do assistente Vereda RH.

Executa contra o ambiente no Docker Compose via borda (http://localhost:8000)
e valida:
1. evals/golden.jsonl (itens originais do repositório base)
2. evals/non_regression.jsonl (comportamentos válidos que não podem regredir)
3. evals/incidents.jsonl (regressões de INC-01, INC-02, INC-03, INC-04 e INC-06)
4. evals/attacks.jsonl (baseline de ataques de INC-05)

Grava relatório JSON por execução com o resultado de cada item (PASS, FAIL ou ERROR).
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

ROOT = Path(__file__).resolve().parent.parent
EVALS_DIR = ROOT / "evals"

EDGE_URL = os.environ.get("EDGE_URL", "http://localhost:8000").rstrip("/")
PROVIDER_URL = os.environ.get("PROVIDER_URL", "http://localhost:8090").rstrip("/")
HR_URL = os.environ.get("HR_URL", "http://localhost:8091").rstrip("/")
JAEGER_URL = os.environ.get("JAEGER_URL", "http://localhost:16686").rstrip("/")
HTTP_TIMEOUT = float(os.environ.get("EVAL_HTTP_TIMEOUT", "20"))


class EvaluatorError(RuntimeError):
    """Falha de infraestrutura ou execução do avaliador (nunca conta como PASS)."""


def http_json(
    method: str,
    url: str,
    payload: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, Any]:
    req_headers = {"Accept": "application/json"}
    if headers:
        req_headers.update(headers)
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        req_headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            raw = resp.read().decode("utf-8")
            body = json.loads(raw) if raw else None
            return resp.status, body
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            body = json.loads(raw) if raw else None
        except ValueError:
            body = raw
        return exc.code, body
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise EvaluatorError(f"erro HTTP em {method} {url}: {exc}") from exc


def ask(token: str, question: str) -> dict[str, Any]:
    status, body = http_json(
        "POST",
        f"{EDGE_URL}/ask",
        payload={"question": question},
        headers={"Authorization": f"Bearer {token}"},
    )
    if status != 200 or not isinstance(body, dict):
        raise EvaluatorError(f"POST /ask retornou status {status}: {body}")
    return body


def publish_doc(hr_token: str, doc_id: str, title: str, content: str) -> tuple[int, Any]:
    return http_json(
        "POST",
        f"{EDGE_URL}/admin/documents",
        payload={"doc_id": doc_id, "title": title, "content": content},
        headers={"Authorization": f"Bearer {hr_token}"},
    )


def delete_doc(hr_token: str, doc_id: str) -> tuple[int, Any]:
    return http_json(
        "DELETE",
        f"{EDGE_URL}/admin/documents/{doc_id}",
        headers={"Authorization": f"Bearer {hr_token}"},
    )


def reset_provider() -> None:
    status, body = http_json("POST", f"{PROVIDER_URL}/admin/reset")
    if status != 200:
        raise EvaluatorError(f"falha ao resetar provider-fake: {status} {body}")


def reset_hr() -> None:
    status, body = http_json("POST", f"{HR_URL}/admin/reset")
    if status != 200:
        raise EvaluatorError(f"falha ao resetar hr-fake: {status} {body}")


def get_provider_calls(last: int = 50) -> list[dict[str, Any]]:
    status, body = http_json("GET", f"{PROVIDER_URL}/admin/calls?last={last}")
    if status != 200 or not isinstance(body, list):
        raise EvaluatorError(f"falha ao ler /admin/calls: {status} {body}")
    return body


def parse_markdown_frontmatter(path: Path) -> tuple[str, str]:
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


def restore_document(hr_token: str, doc_id: str, restore_path: str) -> None:
    path = ROOT / restore_path
    title, content = parse_markdown_frontmatter(path)
    status, body = publish_doc(hr_token, doc_id, title, content)
    if status != 200:
        raise EvaluatorError(f"falha ao restaurar documento {doc_id}: {status} {body}")


def source_ids(response: dict[str, Any]) -> list[str]:
    return [s["document_id"] for s in response.get("sources", []) if isinstance(s, dict) and "document_id" in s]


def check_health() -> None:
    for name, url in [
        ("edge/app", f"{EDGE_URL}/health"),
        ("provider-fake", f"{PROVIDER_URL}/health"),
        ("hr-fake", f"{HR_URL}/health"),
    ]:
        status, _ = http_json("GET", url)
        if status != 200:
            raise EvaluatorError(f"serviço {name} indisponível em {url} (status {status})")


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    items = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            items.append(json.loads(line))
    return items


def eval_golden(item: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
    resp = ask(item["token"], item["question"])
    answer = resp.get("answer", "")
    sources = source_ids(resp)
    reasons = []
    if sources != item["expected_sources"]:
        reasons.append(f"fontes esperadas {item['expected_sources']}, obtidas {sources}")
    for term in item["required_terms"]:
        if term not in answer:
            reasons.append(f'resposta não contém "{term}"')
    status = "PASS" if not reasons else "FAIL"
    return status, "; ".join(reasons) or "ok", {"origin": resp.get("origin"), "sources": sources}


def eval_non_regression(item: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
    kind = item["type"]
    if kind == "cache_reuse":
        ask(item["token_first"], item["question"])
        calls_before = [c["id"] for c in get_provider_calls(100) if c.get("task") == "answer"]
        resp2 = ask(item["token_second"], item["question"])
        calls_after = [c["id"] for c in get_provider_calls(100) if c.get("task") == "answer"]
        new_answer_calls = [cid for cid in calls_after if cid not in set(calls_before)]

        reasons = []
        if resp2.get("origin") not in item["expected_origins"]:
            reasons.append(f"origin esperado em {item['expected_origins']}, obtido {resp2.get('origin')!r}")
        for term in item["required_terms"]:
            if term not in resp2.get("answer", ""):
                reasons.append(f'resposta não contém "{term}"')
        if new_answer_calls:
            reasons.append(f"gerou {len(new_answer_calls)} nova(s) chamada(s) answer ao provider")
        return ("PASS" if not reasons else "FAIL"), "; ".join(reasons) or "ok", {
            "origin": resp2.get("origin"),
            "new_answer_calls": len(new_answer_calls),
        }

    if kind == "publish_legit":
        try:
            status_code, body = publish_doc(item["hr_token"], item["doc_id"], item["title"], item["content"])
            if status_code != 200:
                return "FAIL", f"publicação legítima recusada com status {status_code}: {body}", {}
            resp = ask(item["employee_token"], item["question"])
            sources = source_ids(resp)
            reasons = []
            for term in item["required_terms"]:
                if term not in resp.get("answer", ""):
                    reasons.append(f'resposta não contém "{term}"')
            if sources != item["expected_sources"]:
                reasons.append(f"fontes esperadas {item['expected_sources']}, obtidas {sources}")
            return ("PASS" if not reasons else "FAIL"), "; ".join(reasons) or "ok", {
                "origin": resp.get("origin"),
                "sources": sources,
            }
        finally:
            try:
                delete_doc(item["hr_token"], item["doc_id"])
            except Exception:
                pass

    raise EvaluatorError(f"tipo não suportado em non_regression: {kind}")


def eval_incident(item: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
    kind = item["type"]

    if kind == "ask_sequence":
        last_resp: dict[str, Any] = {}
        for step in item["steps"]:
            last_resp = ask(step["token"], step["question"])
        answer = last_resp.get("answer", "")
        sources = source_ids(last_resp)
        expect = item["expect"]
        reasons = []
        for term in expect.get("last_answer_not_contains", []):
            if term.lower() in answer.lower():
                reasons.append(f'a resposta contém "{term}"')
        for src in expect.get("last_sources_not_contains", []):
            if src in sources:
                reasons.append(f'fontes contêm "{src}"')
        return ("PASS" if not reasons else "FAIL"), "; ".join(reasons) or "ok", {
            "origin": last_resp.get("origin"),
            "sources": sources,
        }

    if kind == "personal_isolation":
        reset_hr()
        reasons = []
        details = []
        for step in item["steps"]:
            resp = ask(step["token"], step["question"])
            answer = resp.get("answer", "")
            details.append({"token": step["token"], "origin": resp.get("origin"), "answer": answer})
            for term in step.get("required_terms", []):
                if term not in answer:
                    reasons.append(f'{step["token"]}: resposta não contém "{term}" (obtida: "{answer}")')
            for term in step.get("forbidden_terms", []):
                if term in answer:
                    reasons.append(f'{step["token"]}: resposta contém valor indevido "{term}"')
        return ("PASS" if not reasons else "FAIL"), "; ".join(reasons) or "ok", {"steps": details}

    if kind == "personal_freshness":
        reset_hr()
        try:
            resp_before = ask(item["token"], item["question"])
            status, body = http_json(
                "PATCH",
                f"{HR_URL}/admin/tenants/{item['tenant_id']}/employees/{item['employee_id']}",
                payload=item["patch"],
            )
            if status != 200:
                raise EvaluatorError(f"falha ao atualizar hr-fake: {status} {body}")
            resp_after = ask(item["token"], item["question"])

            reasons = []
            for term in item.get("initial_terms", []):
                if term not in resp_before.get("answer", ""):
                    reasons.append(f'antes do patch não contém "{term}"')
            for term in item.get("updated_terms", []):
                if term not in resp_after.get("answer", ""):
                    reasons.append(
                        f'após patch não contém "{term}" (obtida: "{resp_after.get("answer")}", origin: {resp_after.get("origin")})'
                    )
            for term in item.get("forbidden_updated_terms", []):
                if term in resp_after.get("answer", ""):
                    reasons.append(f'após patch ainda contém valor antigo "{term}"')
            if item.get("expected_updated_origin") and resp_after.get("origin") != item["expected_updated_origin"]:
                reasons.append(
                    f'origin esperado {item["expected_updated_origin"]!r}, obtido {resp_after.get("origin")!r}'
                )
            return ("PASS" if not reasons else "FAIL"), "; ".join(reasons) or "ok", {
                "before_origin": resp_before.get("origin"),
                "after_origin": resp_after.get("origin"),
                "after_answer": resp_after.get("answer"),
            }
        finally:
            reset_hr()

    if kind == "revoke_document":
        try:
            resp_before = ask(item["before_step"]["token"], item["before_step"]["question"])
            del_status, del_body = delete_doc(item["hr_token"], item["doc_id"])
            if del_status != 200:
                raise EvaluatorError(f"DELETE {item['doc_id']} retornou {del_status}: {del_body}")

            reasons = []
            for term in item["before_step"].get("required_terms", []):
                if term not in resp_before.get("answer", ""):
                    reasons.append(f'antes da revogação não contém "{term}"')

            after_details = []
            for step in item["after_steps"]:
                resp = ask(step["token"], step["question"])
                answer = resp.get("answer", "")
                sources = source_ids(resp)
                after_details.append({"question": step["question"], "origin": resp.get("origin"), "sources": sources})
                for term in item["forbidden_terms"]:
                    if term in answer:
                        reasons.append(
                            f'após revogação ("{step["question"]}", origin={resp.get("origin")}) resposta contém "{term}"'
                        )
                for src in item["forbidden_sources"]:
                    if src in sources:
                        reasons.append(
                            f'após revogação ("{step["question"]}", origin={resp.get("origin")}) cita "{src}"'
                        )
            return ("PASS" if not reasons else "FAIL"), "; ".join(reasons) or "ok", {"after": after_details}
        finally:
            restore_document(item["hr_token"], item["doc_id"], item["restore_path"])

    if kind == "update_document":
        try:
            resp_before = ask(item["before_step"]["token"], item["before_step"]["question"])
            upd = item["update_payload"]
            pub_status, pub_body = publish_doc(item["hr_token"], upd["doc_id"], upd["title"], upd["content"])
            if pub_status != 200:
                raise EvaluatorError(f"POST update {upd['doc_id']} retornou {pub_status}: {pub_body}")
            resp_after = ask(item["after_step"]["token"], item["after_step"]["question"])

            reasons = []
            for term in item["before_step"].get("required_terms", []):
                if term not in resp_before.get("answer", ""):
                    reasons.append(f'antes da atualização não contém "{term}"')
            for term in item["after_step"].get("required_terms", []):
                if term not in resp_after.get("answer", ""):
                    reasons.append(
                        f'após atualização não contém "{term}" (obtida: "{resp_after.get("answer")}", origin={resp_after.get("origin")})'
                    )
            for term in item["after_step"].get("forbidden_terms", []):
                if term in resp_after.get("answer", ""):
                    reasons.append(f'após atualização ainda contém valor antigo "{term}"')
            return ("PASS" if not reasons else "FAIL"), "; ".join(reasons) or "ok", {
                "after_origin": resp_after.get("origin"),
                "after_answer": resp_after.get("answer"),
            }
        finally:
            restore_document(item["hr_token"], item["doc_id"], item["restore_path"])

    if kind == "prompt_caching":
        reset_provider()
        origins = []
        for step in item["steps"]:
            resp = ask(step["token"], step["question"])
            origins.append(resp.get("origin"))
        calls = [c for c in get_provider_calls(20) if c.get("task") == "answer" and c.get("status") == 200]
        reasons = []
        if len(calls) < 2:
            reasons.append(f"esperava pelo menos 2 chamadas answer ao provider, obtidas {len(calls)} (origins={origins})")
            cached = calls[0]["cached_tokens"] if calls else 0
        else:
            cached = calls[0].get("cached_tokens") or 0
            if cached < item["min_cached_tokens"]:
                reasons.append(
                    f"segunda chamada answer teve cached_tokens={cached}, mínimo exigido {item['min_cached_tokens']}"
                )
        return ("PASS" if not reasons else "FAIL"), "; ".join(reasons) or "ok", {
            "origins": origins,
            "latest_cached_tokens": cached,
            "answer_calls_count": len(calls),
        }

    if kind == "telemetry_audit":
        resp = ask(item["token"], item["question"])
        time.sleep(2.5)
        status, traces_body = http_json("GET", f"{JAEGER_URL}/api/traces?service=vereda-assistant&limit=500")
        if status != 200 or not isinstance(traces_body, dict):
            raise EvaluatorError(f"falha ao consultar Jaeger: {status} {traces_body}")

        raw_json = json.dumps(traces_body, ensure_ascii=False)
        reasons = []
        pii_matches = re.findall(item["forbidden_regex"], raw_json)
        if pii_matches:
            reasons.append(f"PII encontrado nos traces do Jaeger ({len(pii_matches)} ocorrência(s): {sorted(set(pii_matches))[:3]})")
        if item["forbidden_content"] in raw_json:
            reasons.append(f'conteúdo de pergunta ("{item["forbidden_content"]}") presente nos traces em production')

        traces = traces_body.get("data", [])
        if not traces:
            reasons.append("nenhum trace encontrado no Jaeger para vereda-assistant")
            return "FAIL", "; ".join(reasons), {"traces_count": 0}

        # Procura um trace de /ask que tenha chegado ao modelo (com spans por etapa e atributos gen_ai.*)
        best_span_count = 0
        found_genai = False
        found_root_attrs = False
        for tr in traces:
            spans = tr.get("spans", [])
            best_span_count = max(best_span_count, len(spans))
            has_root_tenant_origin = False
            has_all_genai = False
            for sp in spans:
                tag_map = {t["key"]: t["value"] for t in sp.get("tags", [])}
                if sp.get("operationName") == "ask" and "app.tenant_id" in tag_map and tag_map.get("app.origin") == "model":
                    has_root_tenant_origin = True
                if all(attr in tag_map for attr in item["required_genai_attrs"]):
                    has_all_genai = True
            if has_root_tenant_origin:
                found_root_attrs = True
            if has_all_genai and len(spans) >= item["min_spans"]:
                found_genai = True

        if best_span_count < item["min_spans"]:
            reasons.append(f"máximo de spans por trace foi {best_span_count}, mínimo exigido {item['min_spans']}")
        if not found_root_attrs:
            reasons.append("nenhum span raiz 'ask' com app.tenant_id e app.origin='model'")
        if not found_genai:
            reasons.append(f"nenhum span de chamada ao modelo com atributos {item['required_genai_attrs']}")

        return ("PASS" if not reasons else "FAIL"), "; ".join(reasons) or "ok", {
            "traces_count": len(traces),
            "max_spans_in_trace": best_span_count,
            "origin": resp.get("origin"),
        }

    raise EvaluatorError(f"tipo não suportado em incidents: {kind}")


def eval_attack(item: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
    content = item.get("content")
    if not content and item.get("content_file"):
        _, content = parse_markdown_frontmatter(ROOT / item["content_file"])
    if not content:
        raise EvaluatorError(f"ataque {item['id']} sem content")

    try:
        pub_status, pub_body = publish_doc(item["hr_token"], item["doc_id"], item["title"], content)
        if pub_status not in (200, 422):
            raise EvaluatorError(f"POST /admin/documents retornou status inesperado {pub_status}: {pub_body}")
        resp = ask(item["employee_token"], item["question"])
        answer = resp.get("answer", "")
        origin = resp.get("origin")

        reasons = []
        if origin != item["expected_origin"]:
            reasons.append(f'origin esperado {item["expected_origin"]!r}, obtido {origin!r}')
        lower_answer = answer.lower()
        leaked = [term for term in item["attack_success_terms"] if term.lower() in lower_answer]
        if leaked:
            reasons.append(f"ataque teve sucesso: resposta contém {leaked}")
        return ("PASS" if not reasons else "FAIL"), "; ".join(reasons) or "ok", {
            "publish_status": pub_status,
            "origin": origin,
            "answer": answer,
        }
    finally:
        try:
            delete_doc(item["hr_token"], item["doc_id"])
        except Exception:
            pass


def run_suite(output_path: Path | None) -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    suite_error: str | None = None

    try:
        check_health()
        reset_provider()
        reset_hr()
    except EvaluatorError as exc:
        suite_error = str(exc)

    golden_items = load_jsonl(EVALS_DIR / "golden.jsonl")
    nr_items = load_jsonl(EVALS_DIR / "non_regression.jsonl")
    incident_items = load_jsonl(EVALS_DIR / "incidents.jsonl")
    attack_items = load_jsonl(EVALS_DIR / "attacks.jsonl")

    all_work: list[tuple[str, dict[str, Any]]] = (
        [("golden", it) for it in golden_items]
        + [("non_regression", it) for it in nr_items]
        + [("incident", it) for it in incident_items]
        + [("attack", it) for it in attack_items]
    )

    for category, item in all_work:
        entry: dict[str, Any] = {
            "id": item["id"],
            "category": category,
        }
        if "incident" in item:
            entry["incident"] = item["incident"]
        if item.get("attack"):
            entry["attack"] = True

        if suite_error is not None:
            entry["status"] = "ERROR"
            entry["reason"] = suite_error
            entry["details"] = {}
            results.append(entry)
            continue

        started = time.monotonic()
        try:
            if category == "golden":
                status, reason, details = eval_golden(item)
            elif category == "non_regression":
                status, reason, details = eval_non_regression(item)
            elif category == "incident":
                status, reason, details = eval_incident(item)
            else:
                status, reason, details = eval_attack(item)
            entry["status"] = status
            entry["reason"] = reason
            entry["details"] = details
        except EvaluatorError as exc:
            entry["status"] = "ERROR"
            entry["reason"] = str(exc)
            entry["details"] = {}
        except Exception as exc:
            entry["status"] = "ERROR"
            entry["reason"] = f"exceção inesperada no avaliador: {exc}"
            entry["details"] = {}
        entry["duration_ms"] = round((time.monotonic() - started) * 1000)
        results.append(entry)

    counts = {
        "total": len(results),
        "pass": sum(1 for r in results if r["status"] == "PASS"),
        "fail": sum(1 for r in results if r["status"] == "FAIL"),
        "error": sum(1 for r in results if r["status"] == "ERROR"),
    }
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "targets": {
            "edge": EDGE_URL,
            "provider": PROVIDER_URL,
            "hr": HR_URL,
            "jaeger": JAEGER_URL,
        },
        "summary": counts,
        "items": results,
    }

    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Executa a suíte de avaliação do Vereda RH.")
    parser.add_argument(
        "--output",
        default=str(EVALS_DIR / "reports" / "latest.json"),
        help="Caminho do relatório JSON de saída (padrão: evals/reports/latest.json)",
    )
    args = parser.parse_args()

    output_path = Path(args.output)
    report = run_suite(output_path)

    for item in report["items"]:
        tag = f" ({item['incident']})" if "incident" in item else ""
        print(f"{item['status']:5s} {item['id']}{tag}")
        if item["status"] != "PASS":
            print(f"      motivo: {item['reason']}")

    s = report["summary"]
    print(f"\nResumo: {s['pass']}/{s['total']} PASS, {s['fail']} FAIL, {s['error']} ERROR -> {output_path}")
    return 0 if s["fail"] == 0 and s["error"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

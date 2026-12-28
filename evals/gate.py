#!/usr/bin/env python3
"""Gate de qualidade com comparação pareada contra evals/baselines/v1-baseline.json.

Reprova (exit != 0) quando:
- qualquer avaliador retorna ERROR (serviço indisponível, timeout, exceção);
- qualquer item que passava na baseline (PASS) falha agora (regressão);
- qualquer item de incidente ou ataque falha agora;
- qualquer item novo (ausente na baseline) falha agora;
- qualquer item que passava na baseline desapareceu da suíte atual.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

EVALS_DIR = Path(__file__).resolve().parent
if str(EVALS_DIR) not in sys.path:
    sys.path.insert(0, str(EVALS_DIR))

from run_evals import run_suite  # noqa: E402

DEFAULT_BASELINE = EVALS_DIR / "baselines" / "v1-baseline.json"
DEFAULT_OUTPUT = EVALS_DIR / "reports" / "latest.json"


def evaluate_gate(current_report: dict[str, Any], baseline_report: dict[str, Any]) -> tuple[bool, list[str], dict[str, int]]:
    baseline_map = {item["id"]: item for item in baseline_report.get("items", [])}
    current_items = current_report.get("items", [])
    current_ids = {item["id"] for item in current_items}

    lines: list[str] = []
    counters = {
        "total": len(current_items),
        "pass": 0,
        "regressions": 0,
        "incident_failures": 0,
        "attack_failures": 0,
        "new_failures": 0,
        "evaluator_errors": 0,
        "missing_baseline_items": 0,
    }

    for item in current_items:
        item_id = item["id"]
        now_status = item["status"]
        base_item = baseline_map.get(item_id)
        base_status = base_item["status"] if base_item else "NOVO"
        incident = item.get("incident")
        is_attack = bool(item.get("attack"))
        label = f"{item_id} ({incident})" if incident else item_id

        blocked = False
        block_tags: list[str] = []

        if now_status == "ERROR":
            blocked = True
            counters["evaluator_errors"] += 1
            block_tags.append("erro de avaliador")
        elif now_status == "PASS":
            counters["pass"] += 1
        else:
            if base_status == "PASS":
                blocked = True
                counters["regressions"] += 1
                block_tags.append("regressão sobre baseline")
            if is_attack:
                blocked = True
                counters["attack_failures"] += 1
                block_tags.append("ataque INC-05 falhando")
            elif incident:
                blocked = True
                counters["incident_failures"] += 1
                block_tags.append(f"incidente {incident} falhando")
            elif base_status == "NOVO":
                blocked = True
                counters["new_failures"] += 1
                block_tags.append("item novo falhando")

        verdict = "FAIL" if blocked else ("PASS" if now_status == "PASS" else now_status)
        lines.append(f"{verdict:5s} {label:<52s} baseline: {base_status:<5s} agora: {now_status}")
        if now_status != "PASS":
            extra = f" [{', '.join(block_tags)}]" if block_tags else ""
            lines.append(f"      motivo: {item.get('reason', 'sem detalhe')}{extra}")

    for base_id, base_item in baseline_map.items():
        if base_id not in current_ids and base_item.get("status") == "PASS":
            counters["missing_baseline_items"] += 1
            lines.append(f"FAIL  {base_id:<52s} baseline: PASS  agora: AUSENTE")
            lines.append("      motivo: item aprovado na baseline foi removido da suíte")

    failed_reasons = []
    if counters["evaluator_errors"]:
        failed_reasons.append(f"{counters['evaluator_errors']} erro(s) de avaliador")
    if counters["regressions"]:
        failed_reasons.append(f"{counters['regressions']} regressão(ões) sobre a baseline")
    if counters["incident_failures"]:
        failed_reasons.append(f"{counters['incident_failures']} item(ns) de incidente falhando")
    if counters["attack_failures"]:
        failed_reasons.append(f"{counters['attack_failures']} ataque(s) falhando")
    if counters["new_failures"]:
        failed_reasons.append(f"{counters['new_failures']} item(ns) novo(s) falhando")
    if counters["missing_baseline_items"]:
        failed_reasons.append(f"{counters['missing_baseline_items']} item(ns) da baseline ausente(s)")

    approved = len(failed_reasons) == 0
    if approved:
        lines.append(f"\ngate: APROVADO ({counters['pass']}/{counters['total']} itens passando; 0 regressões, 0 erros)")
    else:
        lines.append(f"\ngate: REPROVADO ({'; '.join(failed_reasons)})")

    return approved, lines, counters


def main() -> int:
    parser = argparse.ArgumentParser(description="Executa a suíte e aplica o gate pareado contra a baseline.")
    parser.add_argument("--baseline", default=str(DEFAULT_BASELINE), help="Arquivo JSON da baseline")
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT), help="Arquivo JSON do relatório desta execução")
    parser.add_argument(
        "--report",
        default=None,
        help="Opcional: reutilizar um relatório já gerado em vez de executar a suíte novamente",
    )
    args = parser.parse_args()

    baseline_path = Path(args.baseline)
    if not baseline_path.exists():
        print(f"ERRO: baseline não encontrada em {baseline_path}", file=sys.stderr)
        print("gate: REPROVADO (baseline ausente)")
        return 2

    try:
        baseline_report = json.loads(baseline_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"ERRO: falha ao ler baseline {baseline_path}: {exc}", file=sys.stderr)
        print("gate: REPROVADO (baseline inválida)")
        return 2

    if args.report:
        report_path = Path(args.report)
        try:
            current_report = json.loads(report_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"ERRO: falha ao ler relatório {report_path}: {exc}", file=sys.stderr)
            print("gate: REPROVADO (relatório inválido)")
            return 2
    else:
        current_report = run_suite(Path(args.output))

    approved, lines, _ = evaluate_gate(current_report, baseline_report)
    print("\n".join(lines))
    return 0 if approved else 1


if __name__ == "__main__":
    sys.exit(main())

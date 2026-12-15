"""Точка входа CLI: `splitbrain demo`, `splitbrain verify` и `splitbrain learn`."""

from __future__ import annotations

import argparse
import json
import webbrowser
from pathlib import Path

from .orchestrator import DEFAULT_LEGEND, Orchestrator, Taxonomy
from .verify import verify_case


def _format_human_demo(result: dict, verification: dict) -> str:
    """Форматирует итог демо-прогона в понятный русскоязычный отчёт."""
    if "error" in result:
        return (
            f"Задача {result.get('task_id')}: не найдена в локальной таксономии "
            f"({result['error']}). До SOTA ничего не отправлено."
        )

    lines = [
        f"=== Split-Brain симуляция: {result['task_id']} ({result['task_type']}) ===",
        f"Провайдер SOTA: {result['provider']}",
        f"Уровень абстракции (tier): старт L{result['started_tier']} -> итог L{result['tier']}"
        + (" (резервный локальный планировщик L4)" if result["used_fallback"] else ""),
    ]

    refusals = result.get("refusals") or []
    if refusals:
        lines.append(f"\nОтказы SOTA и автоподъём по лестнице ({len(refusals)}):")
        for ref in refusals:
            lines.append(
                f"  - L{ref['tier']}: {ref['kind']} ({ref['reason']}) -> подняли уровень до L{ref['tier'] + 1}"
            )
    else:
        lines.append("\nОтказов SOTA не было (сразу выбран рабочий уровень из таблицы routing).")

    waves = result.get("waves") or []
    lines.append(f"\nВыполненные волны проверок (DAG waves): {len(waves)}")
    for wave in waves:
        lines.append(
            f"  - {wave['wave']} (на уровне L{wave['tier']}): "
            f"действий={wave['actions']}, квитанций={len(wave['receipts'])} "
            f"[{', '.join(wave['receipts'])}]"
        )

    lines.append(
        f"\nИтог в базе кейса: квитанций={result['receipts']}, "
        f"фактов={result['facts']}, рёбер графа={result['edges']}."
    )

    hypotheses = result.get("hypotheses") or []
    if hypotheses:
        lines.append("\nГипотезы SOTA (в токенах Vault — без реальных имён):")
        for hyp in hypotheses:
            lines.append(f"  * {hyp}")

    findings = result.get("local_findings") or []
    if findings:
        lines.append("\nЛокальные находки (Vault → реальные значения, только локально):")
        for finding in findings:
            lines.append(
                f"  - {finding['relation']}: {finding['from']} -> {finding['to']}"
            )

    lines.append("")
    lines.append(_format_human_verify(verification))
    return "\n".join(lines)


def _format_human_verify(verification: dict) -> str:
    """Форматирует итог аудита квитанций на понятном русском языке."""
    status = "ОК — цепочка, подписи и артефакты валидны" if verification["ok"] else "ОШИБКА — обнаружены нарушения целостности"
    lines = [
        f"Аудит квитанций (verify): {status}",
        f"Проверено квитанций: {verification['receipts']}",
    ]
    if verification["errors"]:
        lines.append("Найденные проблемы:")
        for err in verification["errors"]:
            lines.append(f"  ! {err}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="splitbrain",
        description="Split-Brain OSINT симулятор: локальный Vault + SOTA + подписанные квитанции.",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    demo = sub.add_parser(
        "demo",
        help="прогнать встроенный учебный кейс (по умолчанию SIM-001)",
    )
    demo.add_argument(
        "--dir",
        default="demo_case",
        help="каталог, куда сложить SQLite-базы, ключи и блобы кейса",
    )
    demo.add_argument(
        "--task",
        default="SIM-001",
        help="идентификатор задачи из локальной таксономии (data/taxonomy.json)",
    )
    demo.add_argument(
        "--human",
        "-H",
        action="store_true",
        help="вывести понятный пошаговый отчёт на русском вместо сырого JSON",
    )
    demo.add_argument(
        "--legend",
        action="store_true",
        help="прогнать встроенную легенду про кошелёк в кишинёвском метро через локальный intake",
    )

    verify = sub.add_parser(
        "verify",
        help="проверить подписи, хеш-цепочку квитанций и блобы в каталоге кейса",
    )
    verify.add_argument(
        "--dir",
        default="demo_case",
        help="каталог кейса для проверки",
    )
    verify.add_argument(
        "--human",
        "-H",
        action="store_true",
        help="вывести результат проверки понятным текстом на русском",
    )

    learn = sub.add_parser(
        "learn",
        help="показать (или открыть в браузере) интерактивные уроки и шпаргалку",
    )
    learn.add_argument(
        "--open",
        action="store_true",
        help="сразу открыть docs/learn/index.html в браузере по умолчанию",
    )

    args = parser.parse_args(argv)

    if args.cmd == "demo":
        case_dir = Path(args.dir)
        if args.legend:
            orch = Orchestrator(case_dir, seed_world=False)
            try:
                result = orch.run_from_text(DEFAULT_LEGEND)
            finally:
                orch.close()
        else:
            taxonomy = Taxonomy.load_default()
            task_config = taxonomy.data.get("tasks", {}).get(args.task, {})
            scenario = task_config.get("scenario")
            orch = Orchestrator(
                case_dir, taxonomy=taxonomy, scenario=scenario
            )
            try:
                result = orch.run(args.task)
            finally:
                orch.close()
        verification = verify_case(case_dir)
        if args.human:
            print(_format_human_demo(result, verification))
        else:
            print(
                json.dumps(
                    {"result": result, "verification": verification},
                    ensure_ascii=False,
                    indent=2,
                )
            )
        return 0 if verification["ok"] else 1

    if args.cmd == "verify":
        verification = verify_case(Path(args.dir))
        if args.human:
            print(_format_human_verify(verification))
        else:
            print(json.dumps(verification, ensure_ascii=False, indent=2))
        return 0 if verification["ok"] else 1

    if args.cmd == "learn":
        index_path = Path(__file__).resolve().parent.parent / "docs" / "learn" / "index.html"
        if not index_path.exists():
            print(f"Учебный гид не найден по пути: {index_path}")
            return 1
        print(f"Интерактивный гид и шпаргалка: {index_path}")
        if args.open:
            webbrowser.open(index_path.as_uri())
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())

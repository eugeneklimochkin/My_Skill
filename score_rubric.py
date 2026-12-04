#!/usr/bin/env python3
"""Aggregate criterion decisions for Harvey LAB RF.

The script does not make legal decisions. It validates and aggregates decisions
already made by a lawyer or evaluator.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any


PRIORITY_ALIASES = {
    "b": "blocking",
    "blocking": "blocking",
    "блокирующий": "blocking",
    "r": "required",
    "required": "required",
    "обязательный": "required",
    "a": "additional",
    "additional": "additional",
    "дополнительный": "additional",
}

VERDICT_ALIASES = {
    "pass": "pass",
    "пройден": "pass",
    "пройдено": "pass",
    "fail": "fail",
    "не пройден": "fail",
    "не пройдено": "fail",
    "na": "na",
    "n/a": "na",
    "неприменимо": "na",
    "unverified": "unverified",
    "не проверено": "unverified",
    "не подтверждено": "unverified",
}

GATE_PRIORITIES = {"blocking", "required"}
NON_PASSING = {"fail", "unverified"}


class RubricError(ValueError):
    """Raised when an assessment does not match the required schema."""


def _normalize(value: Any, aliases: dict[str, str], field: str, criterion_id: str) -> str:
    if not isinstance(value, str):
        raise RubricError(f"{criterion_id}: поле {field} должно быть строкой")
    key = value.strip().lower()
    if key not in aliases:
        allowed = ", ".join(sorted(set(aliases.values())))
        raise RubricError(f"{criterion_id}: недопустимое значение {field}; допустимо: {allowed}")
    return aliases[key]


def _field(item: dict[str, Any], key: str) -> str:
    value = item.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise RubricError(f"Поле {key} должно быть строкой")
    return value.strip()


def _rows(data: dict[str, Any], allow_empty: bool = False):
    rows = data.get("criteria")
    if not isinstance(rows, list) or (not rows and not allow_empty):
        raise RubricError("Поле criteria должно быть массивом критериев")
    seen: set[str] = set()
    for pos, item in enumerate(rows, start=1):
        if not isinstance(item, dict):
            raise RubricError(f"Критерий #{pos} должен быть объектом")
        cid = _field(item, "id")
        if not cid or cid in seen:
            raise RubricError(f"Критерий #{pos}: отсутствующий или повторяющийся id: {cid}")
        seen.add(cid)
        yield cid, item


def _rubric(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    result = {}
    for cid, item in _rows(data):
        if "verdict" in item:
            raise RubricError(f"{cid}: рубрика должна содержать исходные требования без оценок verdict")
        conditional = item.get("conditional", False)
        if not isinstance(conditional, bool):
            raise RubricError(f"{cid}: conditional должен быть логическим значением")
        result[cid] = {"priority": _normalize(item.get("priority"), PRIORITY_ALIASES, "priority", cid),
                       "conditional": conditional, "title": _field(item, "title")}
    if not any(item["priority"] in GATE_PRIORITIES for item in result.values()):
        raise RubricError("В рубрике нет blocking или required критериев")
    return result


PLACEHOLDERS = {"да", "ок", "ok", "pass", "проверено", "подтверждено", "соответствует",
                "все верно", "критерий пройден", "критерий выполнен", "проверка пройдена",
                "соответствует требованиям", "все проверено", "источник", "материалы дела",
                "не применимо", "неприменимо", "не относится к заданию", "нет", "нет данных",
                "n/a", "todo", "tbd", "файл", "документ", "страница", "раздел"}


def _specific(value: str) -> bool:
    key = " ".join(value.casefold().split()).strip(" .:;!?")
    return any(ch.isalpha() for ch in key) and key not in PLACEHOLDERS


# Accept existing free-text citations with a numbered locator and official links
# to a specific record. A separate locator is useful for named fields or tabs.
INLINE_LOCATOR = re.compile(
    r"(?<!\w)(?:л\.?\s*д\.?|с(?:тр)?\.|стр(?:аниц[аеы])?\.?|лист|т\.|п\.|ч\.|"
    r"ст\.|абз\.|разд\.|прил\.|строк[ае]|ячейка|page[s]?|p{1,2}\.|section|clause|"
    r"№|#)\s*\d+|https?://[^\s/?#]+/(?:[^\s/?#]+|\?[^\s]+)|\b[A-Z]{1,3}\d+\b",
    re.IGNORECASE,
)


def _has_reference(source: str, locator: str) -> bool:
    if not _specific(source):
        return False
    match = INLINE_LOCATOR.search(source)
    if match and (source.lstrip().startswith(("http://", "https://")) or
                  _specific(source[:match.start()].strip(" ,;:-()")) or
                  _specific(source[match.end():].strip(" ,;:-()"))):
        return True
    return bool(locator and (_specific(locator) or locator.isdecimal()))


def normalize_criteria(payload: dict[str, Any], roster=None) -> list[dict[str, Any]]:
    normalized = []
    submitted = set()
    for cid, item in _rows(payload, allow_empty=roster is not None):
        priority = _normalize(item.get("priority"), PRIORITY_ALIASES, "priority", cid)
        expected = roster.get(cid) if roster is not None else None
        if roster is not None and (expected is None or expected["priority"] != priority):
            raise RubricError(f"{cid}: критерий или его приоритет не совпадает с исходной рубрикой")
        submitted.add(cid)
        verdict = _normalize(item.get("verdict"), VERDICT_ALIASES, "verdict", cid)
        reason, source, locator = (_field(item, k) for k in ("reason", "source", "locator"))
        if verdict in {"fail", "na", "unverified"} and not reason:
            raise RubricError(f"{cid}: для {verdict} требуется reason")

        issues = []
        if verdict == "na" and expected and priority in GATE_PRIORITIES and not expected["conditional"]:
            issues.append("В исходной рубрике критерий обязателен без условия")
        if verdict == "pass" or (verdict == "na" and priority in GATE_PRIORITIES):
            if not _specific(reason) or len(reason.split()) < 2:
                issues.append("Не указано, что именно установлено")
            if not _has_reference(source, locator):
                issues.append("Не указан конкретный источник с местом проверки")
        if issues:
            verdict = "unverified"
            reason = "; ".join(issues) + ("; запись оценщика: " + reason if reason else "")
        normalized.append({"id": cid, "title": _field(item, "title") or (expected or {}).get("title", ""),
                           "priority": priority, "verdict": verdict, "reason": reason,
                           "source": source, "locator": locator})

    for cid, expected in (roster or {}).items():
        if cid not in submitted and expected["priority"] in GATE_PRIORITIES:
            normalized.append({"id": cid, "title": expected["title"], "priority": expected["priority"],
                               "verdict": "unverified", "reason": "По критерию исходной рубрики нет оценки",
                               "source": "", "locator": ""})
    return normalized


def _finding(item: dict[str, Any]) -> dict[str, str]:
    return {
        "id": item["id"],
        "title": item["title"],
        "verdict": item["verdict"],
        "reason": item["reason"],
        "source": item["source"],
        "locator": item["locator"],
    }


def score(payload: dict[str, Any], rubric: dict[str, Any] | None = None) -> dict[str, Any]:
    roster = _rubric(rubric) if rubric is not None else None
    if rubric is not None and _field(rubric, "task_id") and _field(rubric, "task_id") != _field(payload, "task_id"):
        raise RubricError("task_id оценки не совпадает с исходной рубрикой")
    criteria = normalize_criteria(payload, roster)
    applicable = [item for item in criteria if item["verdict"] != "na"]
    gate = [item for item in applicable if item["priority"] in GATE_PRIORITIES]
    if not gate:
        raise RubricError("Нет применимых blocking или required критериев")

    failed_blocking = [
        item for item in gate if item["priority"] == "blocking" and item["verdict"] in NON_PASSING
    ]
    failed_required = [
        item for item in gate if item["priority"] == "required" and item["verdict"] in NON_PASSING
    ]
    additional_findings = [
        item
        for item in applicable
        if item["priority"] == "additional" and item["verdict"] in NON_PASSING
    ]

    if failed_blocking:
        status = "НЕПРИГОДНО"
    elif failed_required or roster is None:
        status = "ТРЕБУЕТ ДОРАБОТКИ"
    else:
        status = "ГОТОВО"

    all_pass = status == "ГОТОВО"
    n_passed = sum(item["verdict"] == "pass" for item in applicable)
    n_gate_passed = sum(item["verdict"] == "pass" for item in gate)
    counts = Counter(item["verdict"] for item in criteria)

    return {
        "task_id": str(payload.get("task_id", "")).strip(),
        "status": status,
        "all_pass": all_pass,
        "coverage_issue": "Не передана исходная рубрика; полнота оценки не проверена" if roster is None else "",
        "score": 1.0 if all_pass else 0.0,
        "criterion_pass_rate": round(n_passed / len(applicable), 4) if applicable else 0.0,
        "gate_pass_rate": round(n_gate_passed / len(gate), 4),
        "n_criteria": len(criteria),
        "n_applicable": len(applicable),
        "n_passed": n_passed,
        "n_gate": len(gate),
        "n_gate_passed": n_gate_passed,
        "counts": {
            "pass": counts["pass"],
            "fail": counts["fail"],
            "na": counts["na"],
            "unverified": counts["unverified"],
        },
        "failed_blocking": [_finding(item) for item in failed_blocking],
        "failed_required": [_finding(item) for item in failed_required],
        "additional_findings": [_finding(item) for item in additional_findings],
    }


def load_payload(path: str) -> dict[str, Any]:
    if path == "-":
        data = json.load(sys.stdin)
    else:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise RubricError("Верхний уровень JSON должен быть объектом")
    return data


def self_test() -> None:
    base = {
        "task_id": "self-test",
        "criteria": [
            {
                "id": "B-1",
                "title": "Блокирующий",
                "priority": "blocking",
                "verdict": "pass",
            },
            {
                "id": "R-1",
                "title": "Обязательный",
                "priority": "required",
                "verdict": "pass",
            },
            {
                "id": "A-1",
                "title": "Дополнительный",
                "priority": "additional",
                "verdict": "na",
                "reason": "Не относится к заданию",
            },
        ],
    }
    rubric = {"task_id": base["task_id"], "criteria": [{"id": c["id"], "priority": c["priority"]}
                                                       for c in base["criteria"]]}
    base["criteria"][0].update(reason="Дата приемки совпадает с датой акта", source="Акт.pdf, с. 2")
    base["criteria"][1].update(reason="Срок оплаты указан в договоре", source="Договор.pdf, п. 4")
    ready = score(base, rubric)
    assert ready["status"] == "ГОТОВО"
    assert ready["all_pass"] is True
    assert ready["score"] == 1.0

    required_fail = json.loads(json.dumps(base, ensure_ascii=False))
    required_fail["criteria"][1]["verdict"] = "fail"
    required_fail["criteria"][1]["reason"] = "Требование отсутствует"
    revise = score(required_fail, rubric)
    assert revise["status"] == "ТРЕБУЕТ ДОРАБОТКИ"
    assert revise["all_pass"] is False

    blocking_fail = json.loads(json.dumps(base, ensure_ascii=False))
    blocking_fail["criteria"][0]["verdict"] = "unverified"
    blocking_fail["criteria"][0]["reason"] = "Источник недоступен"
    unsuitable = score(blocking_fail, rubric)
    assert unsuitable["status"] == "НЕПРИГОДНО"
    assert unsuitable["score"] == 0.0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Подсчитать итог Harvey LAB RF по готовым оценкам критериев"
    )
    parser.add_argument("assessment", nargs="?", help="Путь к JSON или - для stdin")
    parser.add_argument("--rubric", help="Исходный task.json с рубрикой, утвержденной до оценки")
    parser.add_argument("-o", "--output", help="Записать итоговый JSON в файл")
    parser.add_argument("--compact", action="store_true", help="Вывести JSON без отступов")
    parser.add_argument("--self-test", action="store_true", help="Запустить встроенные тесты")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.self_test:
        self_test()
        print("self-test: ok")
        return 0

    if not args.assessment:
        print("Ошибка: укажите assessment или --self-test", file=sys.stderr)
        return 2

    try:
        if args.rubric == "-":
            raise RubricError("--rubric требует отдельный файл с исходной рубрикой")
        if args.rubric and args.assessment != "-" and Path(args.rubric).samefile(args.assessment):
            raise RubricError("Рубрика и оценка должны быть отдельными файлами")
        result = score(load_payload(args.assessment), load_payload(args.rubric) if args.rubric else None)
    except (OSError, json.JSONDecodeError, RubricError) as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 2

    indent = None if args.compact else 2
    rendered = json.dumps(result, ensure_ascii=False, indent=indent) + "\n"
    if args.output:
        Path(args.output).write_text(rendered, encoding="utf-8")
    else:
        sys.stdout.write(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

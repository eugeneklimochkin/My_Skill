#!/usr/bin/env python3
import argparse
import json
from datetime import date
from decimal import Decimal, DecimalException, ROUND_DOWN, ROUND_HALF_UP, getcontext
from pathlib import Path

getcontext().prec = 28
MONEY = Decimal("0.01")
ZERO = Decimal("0")
SCOPES = ("batch", "obligation", "contract")


def decimal_value(value, field):
    try:
        number = Decimal(str(value))
    except DecimalException as exc:
        raise ValueError(f"Некорректное значение {field}: {value}") from exc
    if not number.is_finite() or number < 0:
        raise ValueError(f"{field}: требуется конечное неотрицательное число")
    return number


def count_days(item):
    start = date.fromisoformat(item["start"])
    end = date.fromisoformat(item["end"])
    if end < start:
        raise ValueError("Дата окончания раньше даты начала")
    days = (end - start).days
    for field in ("include_start", "include_end"):
        if field in item and not isinstance(item[field], bool):
            raise ValueError(f"{field}: требуется true или false")
    if item.get("include_start", False):
        days += 1
    if not item.get("include_end", True):
        days -= 1
    if days < 0:
        raise ValueError("Получено отрицательное число дней")
    return days


def cap_limit(spec, default_base=None):
    limits = []
    if "cap_amount" in spec:
        limits.append(decimal_value(spec["cap_amount"], "cap_amount"))
    if "cap_percent" in spec:
        if "cap_base" not in spec and default_base is None:
            raise ValueError("Для общего процентного предела укажите cap_base")
        base = decimal_value(spec.get("cap_base", default_base), "cap_base")
        limits.append(base * decimal_value(spec["cap_percent"], "cap_percent") / 100)
    elif "cap_base" in spec:
        raise ValueError("cap_base требует cap_percent")
    if not limits:
        raise ValueError("Для предела требуется cap_amount или cap_percent")
    # The largest whole number of kopecks that does not exceed the limit.
    return min(limits).quantize(MONEY, rounding=ROUND_DOWN)


def calculate_line(item, multiple):
    amount = decimal_value(item["amount"], "amount")
    rate = decimal_value(item["rate_percent"], "rate_percent")
    days = count_days(item)
    line_type = item["type"]
    if line_type == "annual_interest":
        denominator = decimal_value(item.get("days_in_year", 365), "days_in_year")
        if not denominator:
            raise ValueError("days_in_year должен быть больше нуля")
        raw = amount * rate * days / 100 / denominator
    elif line_type == "daily_penalty":
        raw = amount * rate * days / 100
    else:
        raise ValueError(f"Неподдерживаемый тип: {line_type}")
    rounded = raw.quantize(MONEY, rounding=ROUND_HALF_UP)
    if {"cap_scope", "cap_percent", "cap_amount", "cap_base"} & item.keys():
        if item.get("cap_scope", None if multiple else "period") != "period":
            raise ValueError("Для предела строки укажите cap_scope: period; для общего предела используйте cap_groups и cap_ids")
        rounded = min(rounded, cap_limit(item, amount))
    return {
        "label": item.get("label", ""), "type": line_type, "amount": str(amount),
        "rate_percent": str(rate), "days": days, "raw_result": str(raw),
        "result": str(rounded), "cap_applied": rounded < raw.quantize(MONEY, rounding=ROUND_HALF_UP),
    }


def calculate(payload):
    if not isinstance(payload, dict) or not isinstance(payload.get("lines"), list) or not payload["lines"]:
        raise ValueError("Требуется непустой массив lines")
    items = payload["lines"]
    specs = payload.get("cap_groups", [])
    if not isinstance(specs, list):
        raise ValueError("cap_groups должен быть массивом")
    groups = {}
    for spec in specs:
        if not isinstance(spec, dict):
            raise ValueError("Для каждой группы требуется объект")
        key = spec.get("id")
        if not isinstance(key, str) or not key.strip() or key in groups:
            raise ValueError(f"Пустой или повторный id группы: {key}")
        if spec.get("scope") not in SCOPES:
            raise ValueError(f"Для {key} требуется scope: batch, obligation или contract")
        groups[key] = (spec, cap_limit(spec), [])

    rows = []
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            raise ValueError(f"Строка {i + 1}: требуется объект")
        ids = item.get("cap_ids", [])
        if not isinstance(ids, list):
            raise ValueError(f"Строка {i + 1}: cap_ids должен быть массивом")
        scopes = set()
        for key in ids:
            if not isinstance(key, str) or key not in groups:
                raise ValueError(f"Строка {i + 1}: неизвестная группа {key}")
            spec, _, members = groups[key]
            if spec["scope"] in scopes:
                raise ValueError(f"Строка {i + 1}: более одной группы с областью {spec['scope']}")
            scopes.add(spec["scope"])
            members.append(i)
        rows.append(calculate_line(item, len(items) > 1))

    # Mixed limits must form a hierarchy: a lower group may not be split
    # across different parents (including a parent and an uncapped remainder).
    membership = {key: set(members) for key, (_, _, members) in groups.items()}
    for key, (spec, _, members) in groups.items():
        if not members:
            raise ValueError(f"Группа {key} не связана ни с одной строкой")
        for parent, (higher, _, _) in groups.items():
            if SCOPES.index(spec["scope"]) < SCOPES.index(higher["scope"]):
                if membership[key] & membership[parent] and not membership[key] <= membership[parent]:
                    raise ValueError(f"Пересекающиеся пределы {key} и {parent}: уточните состав групп")

    report = []
    for key, (spec, limit, members) in sorted(groups.items(), key=lambda pair: SCOPES.index(pair[1][0]["scope"])):
        remaining = limit
        before = ZERO
        for i in members:
            row = rows[i]
            value = Decimal(row["result"])
            before += value
            allowed = min(value, remaining)
            remaining -= allowed
            row.setdefault("caps", []).append({"id": key, "before": str(value), "after": str(allowed)})
            row["result"] = str(allowed)
            row["cap_applied"] |= allowed < value
        report.append({"id": key, "scope": spec["scope"], "limit": str(limit), "before": str(before),
                       "after": str(limit - remaining), "reduction": str(before - (limit - remaining))})
    total = sum((Decimal(row["result"]) for row in rows), ZERO)
    return {"lines": rows, "cap_groups": report, "total": str(total.quantize(MONEY))}


def main():
    parser = argparse.ArgumentParser(description="Проверяемый расчет процентов и неустойки")
    parser.add_argument("input", type=Path, help="Путь к JSON с массивом lines")
    args = parser.parse_args()
    try:
        payload = json.loads(args.input.read_text(encoding="utf-8"), parse_float=Decimal)
        result = calculate(payload)
    except (ValueError, KeyError, TypeError, DecimalException) as exc:
        parser.exit(2, f"Ошибка расчета: {exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

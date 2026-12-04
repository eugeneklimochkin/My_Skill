import importlib.util
import unittest
from pathlib import Path

path = Path(__file__).resolve().parents[1] / "scripts" / "calculate_claim.py"
spec = importlib.util.spec_from_file_location("claims", path)
claims = importlib.util.module_from_spec(spec)
spec.loader.exec_module(claims)


def line(day, ids=(), **kwargs):
    return {"type": "daily_penalty", "start": f"2026-03-{day:02}", "end": f"2026-03-{day+7:02}",
            "include_start": True, "amount": "10000", "rate_percent": "1", "cap_ids": list(ids), **kwargs}


def group(name, scope="contract", **cap):
    return {"id": name, "scope": scope, **(cap or {"cap_amount": "1000"})}


class CapTests(unittest.TestCase):
    def test_contract_cap_does_not_restart(self):
        r = claims.calculate({"lines": [line(1, ["Д1"]), line(9, ["Д1"])], "cap_groups": [group("Д1")]})
        self.assertEqual([x["result"] for x in r["lines"]], ["800.00", "200.00"])
        self.assertEqual(r["total"], "1000.00")
        self.assertEqual(r["cap_groups"][0]["reduction"], "600.00")

    def test_distinct_period_caps(self):
        r = claims.calculate({"lines": [line(day, cap_scope="period", cap_amount="1000") for day in (1, 9)]})
        self.assertEqual(r["total"], "1600.00")

    def test_partial_payment_and_independent_obligation(self):
        caps = [group("А", "obligation", cap_base="10000", cap_percent="10"), group("Б", "obligation")]
        r = claims.calculate({"cap_groups": caps,
                              "lines": [line(1, ["А"]), line(9, ["А"], amount="5000"), line(9, ["Б"])]})
        self.assertEqual([x["result"] for x in r["lines"]], ["800.00", "200.00", "800.00"])
        self.assertEqual(r["total"], "1800.00")
        self.assertEqual(r["cap_groups"][0]["before"], "1200.00")

    def test_nested_caps_and_uncapped_interest(self):
        caps = [group("Д"), group("п", "batch", cap_amount="600"), group("О", "obligation", cap_amount="950")]
        rows = [line(1, ["Д", "п", "О"]), line(9, ["О", "Д"]), line(17, ["Д"]),
                line(1, type="annual_interest", amount="36500", days_in_year=365)]
        r = claims.calculate({"cap_groups": caps, "lines": rows})
        self.assertEqual([x["result"] for x in r["lines"]], ["600.00", "350.00", "50.00", "8.00"])
        self.assertEqual(r["total"], "1008.00")

    def test_sub_kopeck_ceiling_and_zero_cap(self):
        for limit, result in [("0.018", "0.01"), ("0", "0.00")]:
            r = claims.calculate({"cap_groups": [group("Д", cap_amount="1", cap_percent=limit, cap_base=100)],
                                  "lines": [line(1, ["Д"])]})
            self.assertEqual(r["total"], result)

    def test_refuse_ambiguous_or_malformed_cap(self):
        for caps, rows in [
            ([], [line(1, cap_amount=1000), line(9, cap_amount=1000)]),
            ([group("Д", cap_percent=10)], [line(1, ["Д"])]),
            ([group("Д")], [line(1, ["?"])]),
            ([group("Д"), group("Д")], [line(1, ["Д"])]),
            ([group("Д")], [line(1)]),
            ([group("Д", cap_amount=-1)], [line(1, ["Д"])]),
            ([group("Д")], [line(1, ["Д", "Д"])]),
            ([group("Д"), group("О", "obligation")], [line(1, ["О", "Д"]), line(9, ["О"])]),
        ]:
            with self.subTest(caps=caps, rows=rows), self.assertRaises(ValueError):
                claims.calculate({"cap_groups": caps, "lines": rows})


if __name__ == "__main__":
    unittest.main()

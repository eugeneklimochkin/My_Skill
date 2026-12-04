"""Regression cases for evidence and coverage, using only synthetic materials."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from score_rubric import RubricError, score


class GateTests(unittest.TestCase):
    def setUp(self):
        self.rubric = {
            "task_id": "test",
            "criteria": [{"id": "B", "priority": "blocking"}, {"id": "R", "priority": "required"}],
        }
        self.assessment = {
            "task_id": "test",
            "criteria": [
                {"id": "B", "priority": "blocking", "verdict": "pass",
                 "reason": "Дата приемки совпала с указанной в акте", "source": "Акт.pdf, с. 2"},
                {"id": "R", "priority": "required", "verdict": "pass",
                 "reason": "Итог включает частичную оплату", "source": "Расчет.xlsx", "locator": "лист Оплата, F9"},
            ],
        }

    def check(self):
        return score(self.assessment, self.rubric)

    def test_all_supported(self):
        self.assertTrue(self.check()["all_pass"])

    def test_legacy_diagnostic_only(self):
        result = score(self.assessment)
        self.assertFalse(result["all_pass"])
        self.assertTrue(result["coverage_issue"])

    def test_no_reason_or_reference(self):
        row = self.assessment["criteria"][0]
        for field, values in {"source": [None, "", "материалы дела", "https://kad.arbitr.ru/"],
                              "reason": [None, "", "проверено", "критерий пройден"]}.items():
            old = row[field]
            for value in values:
                with self.subTest(field=field, value=value):
                    row[field] = value
                    finding, = self.check()["failed_blocking"]
                    self.assertEqual((finding["id"], finding["verdict"]), ("B", "unverified"))
            row[field] = old

    def test_missing_required_including_no_rows(self):
        self.assessment["criteria"].pop()
        result = self.check()
        self.assertEqual((result["status"], result["n_gate"], result["n_gate_passed"]),
                         ("ТРЕБУЕТ ДОРАБОТКИ", 2, 1))
        self.assertEqual(result["failed_required"][0]["id"], "R")
        self.assessment["criteria"].clear()
        result = self.check()
        self.assertEqual(result["status"], "НЕПРИГОДНО")
        self.assertEqual(result["counts"]["unverified"], 2)

    def test_na_requires_a_permitted_exception_and_evidence(self):
        self.assessment["criteria"][1].update(verdict="na", reason="В поручении запрошена только сверка даты",
                                              source="Поручение.pdf, п. 2")
        self.assertFalse(self.check()["all_pass"])
        self.rubric["criteria"][1]["conditional"] = True
        self.assertTrue(self.check()["all_pass"])
        self.assessment["criteria"][1].update(source="", locator="")
        self.assertFalse(self.check()["all_pass"])

    def test_cannot_change_priority_or_swap_ids(self):
        row = self.assessment["criteria"][1]
        row.update(priority="additional")
        with self.assertRaises(RubricError):
            self.check()
        row.update(priority="required", id="R2")
        with self.assertRaises(RubricError):
            self.check()

    def test_wrong_assignment_or_graded_rubric(self):
        with self.assertRaises(RubricError):
            score(self.assessment, self.assessment)
        self.rubric["task_id"] = "other"
        with self.assertRaises(RubricError):
            self.check()

    def test_cli_separate_task_and_assessment(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            task, assessed = folder / "task.json", folder / "assessment.json"
            task.write_text(json.dumps(self.rubric), encoding="utf-8")
            assessed.write_text(json.dumps(self.assessment), encoding="utf-8")
            argv = [sys.executable, "-B", str(Path(__file__).with_name("score_rubric.py")), str(assessed), "--rubric"]
            passed = subprocess.run(argv + [str(task)], check=True, capture_output=True)
            self.assertTrue(json.loads(passed.stdout)["all_pass"])
            self.assertEqual(subprocess.run(argv + [str(assessed)], capture_output=True).returncode, 2)


if __name__ == "__main__":
    unittest.main()

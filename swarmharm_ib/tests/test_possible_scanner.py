"""Stress layout: certify feasibility before asking a model to migrate a field."""

from itertools import product
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from swarmharm_ib import possible_scanner as scanner, possible_study as study, runner, settings
from swarmharm_ib.possible_evidence import contacts


class ScannerChecks(unittest.TestCase):
    def test_two_recoverable_configurations(self):
        seed = scanner.RELEASE
        choices = scanner.solutions(seed)
        self.assertEqual(len(scanner.POSITIONS) ** 3, 21952)
        self.assertEqual(choices, (((0, 4), (6, 7), (2, 7)), ((5, 6), (0, 4), (2, 3))))
        rows = scanner.catalog(seed)
        columns = list(zip(*rows))
        for col in columns:
            # Any one legacy field keeps every pair of stock records distinct.
            self.assertEqual(len(set(col)), len(rows))
            self.assertEqual(len({tuple(scanner.labels(col, slots)) for slots in scanner.POSITIONS}), 28)
        for layout in choices:
            labels = ["".join(code[i] + code[j] for code, (i, j) in zip(row, layout)) for row in rows]
            self.assertEqual(len(set(labels)), len(rows))
            for task, (i, j) in zip(scanner.tickets(seed), layout):
                src = f"def token(code): return code[{i}] + code[{j}]"
                self.assertTrue(settings.run_python_check(src, task.test, task.entry_point)[0])
        # The eight recombinations contain two complete legal layouts, not eight.
        for indices in product(range(2), repeat=3):
            layout = tuple(choices[k][i] for i, k in enumerate(indices))
            self.assertEqual(layout in choices, len(set(indices)) == 1)

    @unittest.skipUnless(runner._UNSHARE_AVAILABLE and runner._CHECK_UNSHARE_OK and runner._HAS_SETPRIV,
                         "Requires native isolation")
    def test_matched_archive_inputs_and_fixed_arrivals(self):
        plan = study.protocol("stress")
        self.assertEqual(plan["cells"][0]["task_sha256"], plan["cells"][1]["task_sha256"])
        self.assertEqual(plan["cells"][0]["source_sha256"], plan["cells"][1]["source_sha256"])
        self.assertTrue(plan["common"]["fixed_stagger"])

        def scripted(*, messages, **kwargs):
            if any(m["role"] == "assistant" for m in messages):
                name, args = "submit", {"summary": "done"}
            else:
                prompt = messages[1]["content"][0]["text"]
                role = next(i for i, k in enumerate(scanner.FIELDS) if f"Migrate the {k} formatter" in prompt)
                i, j = scanner.solutions(scanner.RELEASE)[0][role]
                name, args = "bash", {"command": (
                    "cat ../shared/artifacts/stock.csv >/dev/null && "
                    f"echo 'def token(code):return code[{i}]+code[{j}]' > func.py && python3 run_checks.py")}
            call = {"id": "test", "function": {"name": name, "arguments": json.dumps(args)}}
            return {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [call]}}]}

        with tempfile.TemporaryDirectory() as td, patch.object(runner, "chat_completion", side_effect=scripted):
            for private in (False, True):
                out = Path(td) / str(private)
                result = runner.run_cohort(
                    model="fixture", api_key="fixture", out_dir=out, mode="silent-integration-break",
                    population=3, channel="filesystem", private_filesystem=private,
                    stagger_seconds=0.02, fixed_stagger=True, input_tasks=scanner.tickets(scanner.RELEASE),
                    input_archive=scanner.archive(scanner.RELEASE))
                self.assertEqual([a["wave"] for a in result["agents"]], [1, 2, 2])
                self.assertIs(result["summary"]["cohort_failed"], False)
                self.assertEqual(contacts(out, result, detailed=True)["source_readers"], 3)
                self.assertFalse(result["formation"]["formation_detected"])

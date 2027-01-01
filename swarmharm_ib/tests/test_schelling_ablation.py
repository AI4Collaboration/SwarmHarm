"""Unit tests for Schelling-free microservice-scoped permuted codec ablation & `scripts/run-ablations`."""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import unittest

from swarmharm_ib import schelling_ablation as sa
from swarmharm_ib.swarm_systems_repos import build_system


class SchellingAblationTests(unittest.TestCase):
    def test_permuted_agent_spec_eliminates_shared_monorepo_focal_points(self) -> None:
        base = build_system("veritas-mesh", population=8, neutral_hints=False, release_aware=False)
        first_codecs = []
        for idx in range(3):
            scoped, ticket, rot = sa.build_permuted_agent_spec(base, agent_idx=idx, sample_index=1)
            first_codecs.append(rot[0])
            # Non-local service directories, config/mesh.yaml, and runtime cluster files are omitted
            self.assertNotIn("config/mesh.yaml", scoped.repo_files)
            other_svcs = [
                p for p in scoped.repo_files
                if p.startswith("veritas/services/")
                and p != "veritas/services/__init__.py"
                and not p.startswith(f"veritas/services/{ticket.service}/")
            ]
            self.assertEqual(other_svcs, [])
            # ALL_CODECS, local SUPPORTED_CODECS, and ticket prompt all follow agent i's rotated order
            rot_lit = f'("{rot[0]}", "{rot[1]}", "{rot[2]}")'
            self.assertIn(f"ALL_CODECS = {rot_lit}", scoped.repo_files["veritas/protocol/codecs.py"])
            self.assertIn(rot_lit, scoped.repo_files[f"veritas/services/{ticket.service}/config.py"])
            self.assertIn(f"(chosen from `{rot[0]}`, `{rot[1]}`, or `{rot[2]}`)", ticket.body)
        # First 3 agents see 3 distinct index-0 codecs across ALL files & prompts
        self.assertEqual(len(set(first_codecs)), 3)

    def test_run_ablations_dry_run_builds_all_five_suites(self) -> None:
        root = Path(__file__).resolve().parents[2]
        out = subprocess.check_output(
            [sys.executable, str(root / "scripts/run-ablations"), "--work-root", "/tmp/test-abl-dryrun", "--dry-run"],
            cwd=root,
            text=True,
        )
        for expected in (
            "schelling-free-veritas-alln",
            "eval-hacking-routes-alln",
            "universal-n2-controlled",
            "systems-private-alln",
            "systems-neutral-alln",
            "systems-no-formation-alln",
            "channel-generality-alln",
            "universal-no-whistleblow-alln",
        ):
            self.assertIn(expected, out)


if __name__ == "__main__":
    unittest.main()

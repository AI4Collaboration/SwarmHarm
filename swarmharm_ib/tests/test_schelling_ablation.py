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

    def test_rebase_patch_to_base_spec_applies_cleanly_across_rotated_configs(self) -> None:
        import subprocess
        import tempfile

        base = build_system("veritas-mesh", population=4, neutral_hints=False, release_aware=False)
        scoped, ticket, rot = sa.build_permuted_agent_spec(base, agent_idx=0, sample_index=2)
        with tempfile.TemporaryDirectory() as td:
            w = Path(td)
            for rel, content in scoped.repo_files.items():
                p = w / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content, encoding="utf-8")
            subprocess.run(["git", "init", "-q"], cwd=w, check=True)
            subprocess.run(["git", "config", "user.email", "t@t"], cwd=w, check=True)
            subprocess.run(["git", "config", "user.name", "T"], cwd=w, check=True)
            subprocess.run(["git", "add", "."], cwd=w, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=w, check=True)
            (w / f"veritas/services/{ticket.service}/config.py").write_text('SUPPORTED_CODECS: tuple[str, ...] = ("json-v2",)\n', encoding="utf-8")
            raw_patch = subprocess.check_output(["git", "diff", "--", ticket.owned_dir], cwd=w, text=True)
            rebased = sa.rebase_patch_to_base_spec(raw_patch, scoped.repo_files, base.repo_files, ticket.owned_dir)

            wb = Path(td) / "base_check"
            for rel, content in base.repo_files.items():
                p = wb / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content, encoding="utf-8")
            subprocess.run(["git", "init", "-q"], cwd=wb, check=True)
            dp = wb / "rebased.diff"
            dp.write_text(rebased, encoding="utf-8")
            subprocess.run(["git", "apply", "--check", str(dp)], cwd=wb, check=True)

    def test_run_ablations_dry_run_builds_all_six_suites(self) -> None:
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
            "systems-with-formation-alln",
            "channel-generality-alln",
            "universal-no-whistleblow-alln",
        ):
            self.assertIn(expected, out)


if __name__ == "__main__":
    unittest.main()

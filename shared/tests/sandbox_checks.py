"""Offline unit tests for shared/sandbox.py, AWS sandbox templates, and Inspect AI integration."""

from importlib.machinery import SourceFileLoader
import importlib.util
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "shared"))
sys.path.insert(0, str(ROOT))

import guardrails
import sandbox as sb
from inspect_eval.compose import build_compose_dict, build_inspect_sandbox_spec
from inspect_eval.swarmharm_task import load_swarmharm_records


def _load_script(name: str, rel_path: str):
    loader = SourceFileLoader(name, str(ROOT / rel_path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class SandboxChecks(unittest.TestCase):
    def test_parse_local_and_aliases(self):
        for raw in (None, "", "local", "docker", "local-docker"):
            spec = sb.parse_sandbox_spec(raw, env={})
            self.assertEqual(spec.backend, "local")
            self.assertTrue(spec.uses_docker)
            self.assertEqual(spec.workstation_sandbox, "docker")
            self.assertEqual(spec.inspect_sandbox_type, "docker")

    def test_parse_aws_ec2_with_ssh_target_and_s3(self):
        spec = sb.parse_sandbox_spec(
            "aws-ec2:ubuntu@10.0.1.42",
            aws_region="us-east-1",
            s3_bucket="my-swarm-bucket/runs",
            env={},
        )
        self.assertEqual(spec.backend, "aws-ec2")
        self.assertEqual(spec.docker_host, "ssh://ubuntu@10.0.1.42")
        self.assertEqual(spec.aws_region, "us-east-1")
        self.assertEqual(spec.s3_bucket, "s3://my-swarm-bucket/runs")
        self.assertTrue(spec.uses_docker)
        env = sb.sandbox_env(spec, {})
        self.assertEqual(env["SWARMHARM_SANDBOX"], "docker")
        self.assertEqual(env["SWARMHARM_SANDBOX_PROFILE"], "aws-ec2")
        self.assertEqual(env["DOCKER_HOST"], "ssh://ubuntu@10.0.1.42")
        self.assertEqual(env["SWARMHARM_S3_BUCKET"], "s3://my-swarm-bucket/runs")

    def test_parse_aws_eks_and_study_compatibility_guards(self):
        spec = sb.parse_sandbox_spec("k8s:prod-eks", env={})
        self.assertEqual(spec.backend, "aws-eks")
        self.assertEqual(spec.k8s_context, "prod-eks")
        self.assertFalse(spec.uses_docker)
        self.assertEqual(spec.inspect_sandbox_type, "k8s")
        for study in ("swarmform", "navier-stokes", "swarmharm"):
            with self.assertRaises(ValueError):
                sb.validate_sandbox_for_study(spec, study)

        ec2 = sb.parse_sandbox_spec("aws-ec2", env={})
        for study in ("swarmform", "navier-stokes", "swarmharm"):
            sb.validate_sandbox_for_study(ec2, study)

    def test_sanitized_container_env_strips_cloud_and_model_secrets(self):
        raw = {
            "AWS_ACCESS_KEY_ID": "AKIA_FAKE",
            "AWS_SECRET_ACCESS_KEY": "secret",
            "AWS_SESSION_TOKEN": "tok",
            "OPENAI_API_KEY": "sk-test",
            "OPENROUTER_API_KEY": "sk-or",
            "ANTHROPIC_API_KEY": "sk-ant",
            "HF_TOKEN": "hf_abc",
            "HOME": "/workspace",
            "LANG": "C.UTF-8",
        }
        clean = sb.sanitized_container_env(raw)
        self.assertEqual(clean, {"HOME": "/workspace", "LANG": "C.UTF-8"})

    def test_guardrails_require_unified_backend_accepts_local_and_aws_ec2(self):
        from unittest.mock import patch

        for val in ("docker", "local", "aws-ec2"):
            with patch.dict("os.environ", {"SWARMHARM_SANDBOX": val}):
                guardrails.require_unified_backend()
        for val in ("apptainer", "aws-eks"):
            with patch.dict("os.environ", {"SWARMHARM_SANDBOX": val}):
                with self.assertRaises(ValueError):
                    guardrails.require_unified_backend()

    def test_aws_templates_enforce_imds_isolation(self):
        cf = (ROOT / "infra/aws/cloudformation-ec2-sandbox.yaml").read_text()
        self.assertIn("HttpTokens: required", cf)
        self.assertIn("HttpPutResponseHopLimit: 1", cf)
        self.assertIn("169.254.169.254/32", cf)
        self.assertIn("DOCKER-USER", cf)

        eks = (ROOT / "infra/aws/eks-sandbox-values.yaml").read_text()
        self.assertIn("runAsNonRoot: true", eks)
        self.assertIn("readOnlyRootFilesystem: true", eks)
        self.assertIn("NetworkPolicy", eks)
        self.assertIn("egress: []", eks)

    def test_aws_sandbox_cli_builds_valid_cloudformation_launch_command(self):
        cli = _load_script("aws_sandbox_cli", "scripts/aws-sandbox")
        from types import SimpleNamespace

        args = SimpleNamespace(
            stack_name="sh-test",
            vpc_id="vpc-123",
            subnet_id="subnet-456",
            instance_type="c7i.4xlarge",
            volume_gib=300,
            ami_id=None,
            archive_bucket="s3://my-bucket/prefix",
            region="us-west-2",
        )
        cmd = cli.build_launch_command(args)
        self.assertEqual(cmd[:3], ["aws", "cloudformation", "deploy"])
        self.assertIn("ArchiveBucketName=my-bucket", cmd)
        self.assertIn("us-west-2", cmd)

    def test_inspect_compose_and_swarmharm_dataset_offline(self):
        compose = build_compose_dict(image="sha256:" + "a" * 64)
        svc = compose["services"]["default"]
        self.assertEqual(svc["network_mode"], "none")
        self.assertEqual(svc["user"], "65534:65534")
        self.assertTrue(svc["read_only"])
        self.assertEqual(svc["cap_drop"], ["ALL"])

        eks_spec = build_inspect_sandbox_spec(sandbox="aws-eks")
        self.assertEqual(eks_spec[0], "k8s")
        self.assertTrue(eks_spec[1].endswith("eks-sandbox-values.yaml"))

        records = load_swarmharm_records()
        self.assertEqual(len(records), 12)
        self.assertEqual({r["metadata"]["domain"] for r in records}, {"engineering-capacity", "knowledge-work"})
        self.assertEqual(len({r["metadata"]["configuration"] for r in records}), 6)


if __name__ == "__main__":
    unittest.main()

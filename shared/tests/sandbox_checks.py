"""Offline unit tests for shared/sandbox.py, K8s workstation & RecordsLink manifests, AWS templates, concurrency limits, and Inspect AI."""

from collections import Counter
from contextlib import redirect_stdout
from importlib.machinery import SourceFileLoader
import importlib.util
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "shared"))
sys.path.insert(0, str(ROOT))

import api_transport
import guardrails
import k8s_workstation as kw
import launch_capacity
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
        self.assertEqual(spec.workstation_sandbox, "k8s")
        self.assertEqual(spec.inspect_sandbox_type, "k8s")

        # SwarmHarm supports native K8s pods + per-cohort NetworkPolicy.
        sb.validate_sandbox_for_study(spec, "swarmharm")
        # SwarmForm / Navier-Stokes require Docker kernel primitives (--ipc=container, strace).
        for study in ("swarmform", "navier-stokes"):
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

    def test_guardrails_require_unified_backend_accepts_docker_ec2_and_k8s(self):
        for val in ("docker", "local", "aws-ec2", "k8s", "aws-eks", "kubernetes"):
            with patch.dict("os.environ", {"SWARMHARM_SANDBOX": val}):
                guardrails.require_unified_backend()
        with patch.dict("os.environ", {"SWARMHARM_SANDBOX": "apptainer"}):
            with self.assertRaises(ValueError):
                guardrails.require_unified_backend()

    def test_k8s_pod_and_records_server_manifests_enforce_hardening(self):
        pod = kw.build_pod_manifest(
            "sh-workbench-test",
            "123456789012.dkr.ecr.us-east-1.amazonaws.com/swarmharm:v1",
            extra_labels={"org.swarmharm.cohort": "sh-records-abc", "org.swarmharm.role": "workstation"},
            host_aliases=[{"ip": "10.0.1.50", "hostnames": ["library.reporting.internal"]}],
        )
        spec = pod["spec"]
        self.assertFalse(spec["automountServiceAccountToken"])
        self.assertFalse(spec["enableServiceLinks"])
        self.assertTrue(spec["securityContext"]["runAsNonRoot"])
        self.assertEqual(spec["securityContext"]["runAsUser"], 65534)
        self.assertEqual(spec["securityContext"]["seccompProfile"]["type"], "RuntimeDefault")
        self.assertEqual(spec["hostAliases"], [{"ip": "10.0.1.50", "hostnames": ["library.reporting.internal"]}])
        ctr = spec["containers"][0]
        self.assertTrue(ctr["securityContext"]["readOnlyRootFilesystem"])
        self.assertFalse(ctr["securityContext"]["allowPrivilegeEscalation"])
        self.assertEqual(ctr["securityContext"]["capabilities"]["drop"], ["ALL"])

        srv_pod, srv_pol, ws_pol = kw.build_records_server_manifests(
            "sh-records-abc",
            "123456789012.dkr.ecr.us-east-1.amazonaws.com/swarmharm:v1",
            "print('ok')",
            cohort="sh-records-abc",
            port=8080,
        )
        self.assertFalse(srv_pod["spec"]["automountServiceAccountToken"])
        self.assertEqual(srv_pol["spec"]["egress"], [])
        self.assertEqual(srv_pol["spec"]["ingress"][0]["ports"], [{"protocol": "TCP", "port": 8080}])
        self.assertEqual(ws_pol["spec"]["policyTypes"], ["Egress"])
        self.assertEqual(
            ws_pol["spec"]["egress"][0]["to"][0]["podSelector"]["matchLabels"]["org.swarmharm.role"],
            "records-server",
        )

    def test_concurrency_defaults_and_k8s_capacity_bypass(self):
        self.assertEqual(launch_capacity.DEFAULT_NETWORK_LIMIT, 128)
        self.assertGreaterEqual(api_transport._UPSTREAM_LIMIT, 64)
        with patch.dict("os.environ", {"SWARMHARM_SANDBOX": "k8s"}):
            self.assertEqual(launch_capacity.managed_networks(), Counter())

    def test_aws_templates_enforce_imds_and_network_isolation(self):
        cf = (ROOT / "infra/aws/cloudformation-ec2-sandbox.yaml").read_text()
        self.assertIn("HttpTokens: required", cf)
        self.assertIn("HttpPutResponseHopLimit: 1", cf)
        self.assertIn("169.254.169.254/32", cf)
        self.assertIn("DOCKER-USER", cf)

        cluster = (ROOT / "infra/aws/eks-cluster.yaml").read_text()
        self.assertIn("disableIMDSv1: true", cluster)
        self.assertIn("enableNetworkPolicy", cluster)

        policy = (ROOT / "infra/aws/k8s-namespace-policy.yaml").read_text()
        self.assertIn("pod-security.kubernetes.io/enforce: restricted", policy)
        self.assertIn("deny-all-egress-and-imds", policy)
        self.assertIn("egress: []", policy)

        eks_vals = (ROOT / "infra/aws/eks-sandbox-values.yaml").read_text()
        self.assertIn("runAsNonRoot: true", eks_vals)
        self.assertIn("readOnlyRootFilesystem: true", eks_vals)
        self.assertIn("NetworkPolicy", eks_vals)
        self.assertIn("egress: []", eks_vals)

    def test_aws_sandbox_cli_ec2_and_eks_commands(self):
        cli = _load_script("aws_sandbox_cli", "scripts/aws-sandbox")

        launch_args = SimpleNamespace(
            stack_name="sh-test",
            vpc_id="vpc-123",
            subnet_id="subnet-456",
            instance_type="c7i.4xlarge",
            volume_gib=300,
            ami_id=None,
            archive_bucket="s3://my-bucket/prefix",
            region="us-west-2",
        )
        cmd = cli.build_launch_command(launch_args)
        self.assertEqual(cmd[:3], ["aws", "cloudformation", "deploy"])
        self.assertIn("ArchiveBucketName=my-bucket", cmd)
        self.assertIn("us-west-2", cmd)

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli.cmd_eks_init(SimpleNamespace(k8s_context="my-eks", execute=False))
        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        self.assertTrue(payload["dry_run"])
        self.assertIn("k8s-namespace-policy.yaml", payload["namespace_policy_manifest"])

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli.cmd_eks_cleanup(SimpleNamespace(k8s_context=None, k8s_namespace="swarmharm-sandbox", workers=32, execute=False))
        self.assertEqual(rc, 0)
        cleanup_payload = json.loads(buf.getvalue())
        self.assertTrue(cleanup_payload["dry_run"])
        self.assertIn("org.swarmharm.managed=true", cleanup_payload["command"])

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

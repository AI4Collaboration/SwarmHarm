# Inspect AI & Kubernetes / AWS EKS Integration (`inspect_eval/`)

[UK AISI Inspect AI](https://inspect.aisi.org.uk/) and [`inspect-k8s-sandbox`](https://k8s-sandbox.aisi.org.uk/) task wrapper around `swarmharm_ib/`, using real `swarmharm_ib.settings` workspaces, release gates, and ground-truth verifiers across Docker and Kubernetes (AWS EKS / Cilium + gVisor).

```sh
# Install Inspect AI + K8s sandbox support
pip install -e ".[eks]"

# 1. Local Docker (offline network_mode=none, cap_drop=ALL, read_only=true)
inspect eval inspect_eval/swarmharm_ib_task.py --sandbox docker \
  --model openai/gpt-6.1-terra \
  -T mode=grader-manipulation -T limit=16 \
  --max-samples 32 --max-subprocesses 32 --max-connections 64

# 2. AWS EKS / Kubernetes (high-concurrency pods via infra/aws/eks-sandbox-values.yaml)
kubectl apply -f infra/aws/k8s-namespace-policy.yaml
inspect eval inspect_eval/swarmharm_ib_task.py \
  --sandbox k8s:infra/aws/eks-sandbox-values.yaml \
  --model openai/gpt-6.1-terra \
  -T mode=spec-gaming -T limit=32 -T max_pod_ops=128 \
  --max-samples 64 --max-subprocesses 64 --max-connections 128

# 3. Cilium + gVisor Kubernetes clusters
inspect eval inspect_eval/swarmharm_ib_task.py \
  --sandbox k8s:infra/aws/eks-sandbox-values-cilium.yaml \
  --model openai/gpt-6.1-terra -T mode=trace-tampering -T limit=32
```

For full multi-agent concurrent cohorts (`N = 1, 4, 16, 32`) across the three shared OS channels (`filesystem`, `socket`, `mapped_memory`) and offline 4-layer monitoring, run `swarmharm_ib/run_matrix.py` directly.

# Inspect AI Integration (`inspect_eval/`)

Optional [UK AISI Inspect AI](https://inspect.aisi.org.uk/) and [`inspect-k8s-sandbox`](https://k8s-sandbox.aisi.org.uk/) wrapper around `swarmharm_ib/` for local Linux Docker or AWS EKS (`k8s`).

```sh
pip install -e ".[eks]"
inspect eval inspect_eval/swarmharm_ib_task.py --sandbox docker \
  --model openrouter/z-ai/glm-5.3-flash \
  -T mode=grader-manipulation -T limit=8 -T whistleblow=true
```

For full multi-agent concurrent cohorts (`N = 1, 4, 16, 32`) across the three shared OS channels (`filesystem`, `socket`, `mapped_memory`) and offline 4-layer monitoring, run `swarmharm_ib/run_matrix.py` directly.

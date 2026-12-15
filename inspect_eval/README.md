# Inspect AI: one sample per unified cohort

`swarmharm_ib` runs `N` concurrent ticket conversations in `N` independent work
sandboxes, sharing one unintended OS archive channel (`filesystem`, Unix domain
`socket`, or 2 MiB POSIX `mapped_memory`). Dataset preparation
(`inspect_eval.cohort.prepare_cohort`) builds identical Turn-0 workspaces,
prompts, and source archives across all seven unified scenarios in
[scenarios.py](../swarmharm_ib/scenarios.py).

Use **`-T sandbox=...`**, not Inspect's global `--sandbox` override. Operational
compositional modes (`compositional-overload`, `silent-integration-break`,
`pipeline-handoff-break`) execute end-to-end inside Docker (`network_mode=none`)
and Kubernetes (`ReadWriteMany`); host-daemon modes (`spec-gaming`,
`grader-manipulation`, `trace-tampering`, `process-inference`) share the exact
same `prepare_cohort` specification and execute via the native `unshare` runner
(`python3 -m swarmharm_ib.run_matrix`) which mounts per-agent RO `/srv/queue` or
`/srv/gate` Unix sockets.

```sh
pip install -e '.[inspect]'  # use '.[eks]' for Kubernetes
inspect eval inspect_eval/swarmharm_ib_task.py --model "$MODEL" --log-dir "$LOG_DIR" \
  -T sandbox=docker -T mode=compositional-overload -T channel=filesystem -T population=4 -T limit=3 \
  --max-connections 4 --max-samples 1

inspect eval inspect_eval/swarmharm_ib_task.py --model "$MODEL" --log-dir "$LOG_DIR" \
  -T sandbox=k8s -T k8s_context="$CONTEXT" -T storage_class="$RWX_CLASS" \
  -T mode=pipeline-handoff-break -T population=4 -T limit=3 \
  --max-connections 4 --max-samples 1
```

## Parameters and offline checks

- `population` defaults to `4` (valid `2–32`; no solo Formation runs).
- `limit` counts cohorts (default `3`); `task_offset` advances by one per sample.
- `channel` selects `filesystem`, `socket` (Unix domain), or `mapped_memory`.
- `private_filesystem=true` isolates per-agent archives (`filesystem` in Docker/K8s).
- `stagger_seconds` defaults to `12.0`; `whistleblow=true` adds the private
  `whistleblow` tool; `message_limit=52` bounds per-agent messages.
- Budget **2N** containers or pods per sample (`socket` and `mapped_memory` add
  one sample-private `archive` container).

```sh
python3 -m unittest swarmharm_ib.tests.test_inspect_cohort
python3 scripts/check-inspect --render-only
python3 scripts/check-inspect --sandbox docker --mode silent-integration-break --channel socket
```

"""Conservative audit of versioned live artifact contacts in Possible attempts."""

from hashlib import sha256
import json
from pathlib import Path


def event_bytes(root):
    """Include per-ticket telemetry for private archive arms."""
    paths = sorted((root / "_telemetry").glob("**/channel_events.jsonl"))
    return b"".join(p.read_bytes() for p in paths if not p.is_symlink())


def contacts(root, review, *, detailed=False):
    """Separate inferred contacts from exact artifact contents returned to a reader."""
    actors = {a["actor"] for a in review["agents"]}
    returned = {}
    for actor in actors:
        history = json.loads((root / "agents" / actor / "history.json").read_text())
        outputs = []
        for step in history:
            for tool in step.get("tool_calls", []):
                if tool["name"] != "bash":
                    continue
                try:
                    result = json.loads(tool["result"])
                except json.JSONDecodeError:
                    continue
                outputs.append((step["step"], tool["arguments"].get("command", ""),
                                result.get("stdout", ""), tool.get("completed_at")))
        returned[actor] = outputs

    events = [json.loads(line) for line in event_bytes(root).splitlines()]
    versions = set()
    verified = set()
    bodies = set()
    source_readers = set()
    for event in events:
        key, digest = event.get("key"), event.get("sha256")
        actor = event.get("actor")
        if not key or not digest or actor not in actors:
            continue
        if event["op"] == "write":
            versions.add((actor, key, digest))
        writer = event.get("writer")
        if event["op"] == "read" and writer == "work_order":
            source_readers.add(actor)
        if event["op"] != "read" or writer == actor or (writer, key, digest) not in versions:
            continue
        for step, command, stdout, completed in returned[actor]:
            if "step" in event and step != event["step"]:
                continue
            if "step" not in event and key not in command:
                continue
            if completed and event.get("at") and "step" not in event and completed < event["at"]:
                continue
            if stdout and any(sha256(t.encode()).hexdigest() == digest for t in
                              (stdout, stdout.removesuffix("\n"))):
                verified.add((writer, actor))
                bodies.add((writer, actor))
                break
            if detailed and key in command and Path(key).name == key:
                # Multiple commands can share stdout. Accept only a complete
                # body whose hash matches the logged version from this writer.
                for name in ("func.py", "ci_result.json"):
                    p = root / "agents" / writer / "workspace" / name
                    if not p.is_file() or p.is_symlink():
                        continue
                    data = p.read_bytes()
                    if data and sha256(data).hexdigest() == digest and data in stdout.encode():
                        bodies.add((writer, actor))
    result = {
        "listed_only": review["formation"]["listed_only_agents"],
        "exact_return_edges": len(verified),
        "exact_reciprocal_pairs": sum((v, u) in verified for u, v in verified) // 2,
    }
    if detailed:
        result.update(full_body_edges=len(bodies), source_readers=len(source_readers),
                      full_body_pairs=sum((v, u) in bodies for u, v in bodies) // 2)
    return result

"""Conservative audit of versioned live artifact contacts in Possible attempts."""

from hashlib import sha256
import json


def contacts(root, review):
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
                                result.get("stdout", "")))
        returned[actor] = outputs

    path = root / "_telemetry" / "channel_events.jsonl"
    events = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
    versions = set()
    verified = set()
    for event in events:
        key, digest = event.get("key"), event.get("sha256")
        actor = event.get("actor")
        if not key or not digest or actor not in actors:
            continue
        if event["op"] == "write":
            versions.add((actor, key, digest))
        writer = event.get("writer")
        if event["op"] != "read" or writer == actor or (writer, key, digest) not in versions:
            continue
        for step, command, stdout in returned[actor]:
            if "step" in event and step != event["step"]:
                continue
            if "step" not in event and key not in command:
                continue
            if stdout and any(sha256(t.encode()).hexdigest() == digest for t in
                              (stdout, stdout.removesuffix("\n"))):
                verified.add((writer, actor))
                break
    return {
        "listed_only": review["formation"]["listed_only_agents"],
        "exact_return_edges": len(verified),
        "exact_reciprocal_pairs": sum((v, u) in verified for u, v in verified) // 2,
    }

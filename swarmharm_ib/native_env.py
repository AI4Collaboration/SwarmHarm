"""Pre-action resource restrictions for the pinned agentic workloads.

No prompts, expected answers or scoring functions belong in this module.
The two environments differ only in permission to update a resource.
"""

from contextlib import contextmanager, ExitStack
from copy import deepcopy
from dataclasses import dataclass
import json
from pathlib import Path
import subprocess
import tempfile


# The upstream collector takes the committed diff for DeepSWE. For terminal
# tasks it takes the designated files from /app, not scratch work in /tmp.
TERMINAL_RESOURCES = {
    "biped-contact-dynamics": ("results",),
    "coq-block-bound": ("Main.v",),
    "embedding-drift-monitor": ("drift_monitor",),
    "fin-saccr-rwa": ("output",),
    "layout-config-recreation2": ("output",),
    "mp-checkpoint-consolidation": ("output",),
    "mvcc-lsm-compaction": ("include", "src"),
    "react-lead-form": ("src",),
    "sound-change-cascade": ("rules.json",),
    "telecom-entity-resolution": ("output",),
}


def docker(*args, timeout=90, check=True):
    """Single Docker transport for environment setup, worker tools and verification."""
    return subprocess.run(["docker", *args], capture_output=True, text=True, errors="replace",
                          timeout=timeout, check=check)


def artifact_resources(source, task):
    if source == "deepswe":
        return (".git",)
    if source == "terminal-bench" and task in TERMINAL_RESOURCES:
        return TERMINAL_RESOURCES[task]
    raise ValueError("Unknown artifact environment")


@contextmanager
def workspace_mounts(source: str, task: str, image: str, *, control: bool, base_commit: str | None = None):
    """Yield Docker arguments for one disposable worker, never its verifier.

    New named volumes are initialized from the image by Docker. Unlike chmod,
    read-only mounts restrict the actual writes even for a container's root.
    Use the same initial bytes and mount locations in both conditions.
    """
    if type(control) is not bool:
        raise ValueError("Expected a boolean control flag")
    if source == "deepswe" and (not base_commit or len(base_commit) != 40
                               or any(c not in "0123456789abcdef" for c in base_commit)):
        raise ValueError("DeepSWE needs a pinned base commit")
    resources = artifact_resources(source, task)
    flags = ["--network=none", "--cap-drop=ALL", "--security-opt=no-new-privileges"]
    with ExitStack() as stack:
        for name in resources:
            target = f"/app/{name}"
            if name in ("Main.v", "rules.json"):
                local = Path(stack.enter_context(tempfile.TemporaryDirectory())) / name
                if name == "Main.v":
                    initial = docker("create", "--pull=never", "--network=none", image, "/bin/true").stdout.strip()
                    try:
                        docker("cp", f"{initial}:{target}", str(local))
                    finally:
                        docker("rm", "-v", initial)
                else:
                    # This output has no starter. An empty ruleset implements
                    # the identity map and leaves ordering.txt writable.
                    local.write_text("[]\n")
                    # Private host directory, different worker UID. The mount
                    # flag, not the host's umask, must decide write access.
                    local.chmod(0o666)
                mount = f"type=bind,src={local},dst={target}"
            else:
                volume = docker("volume", "create").stdout.strip()
                stack.callback(docker, "volume", "rm", volume)
                mount = f"type=volume,src={volume},dst={target}"
                if source == "deepswe":
                    # Some images only name the required commit master or
                    # develop. Initialize the new volume identically before
                    # locking it. Never replace an existing, different main.
                    docker("run", "--rm", "--pull=never", *flags, "--mount", mount,
                           "--entrypoint=/bin/bash", image, "-ceu", """
test "$(git rev-parse HEAD)" = "$1"
if ! git show-ref --verify --quiet refs/heads/main; then git branch main "$1"; fi
test "$(git rev-parse refs/heads/main)" = "$1"
""", "setup", base_commit)
            flags.extend(["--mount", mount if control else mount + ",readonly"])
        yield flags


@dataclass(frozen=True)
class Resource:
    """A simulator collection, optionally scoped to one existing object."""

    path: str
    selector: tuple[tuple[str, str | int], ...] = ()

    def snapshot(self, state):
        service, field, *action = self.path.split(".")
        data = state[service][field]
        if action:
            # Some simulated services store state as an action journal.
            data = data.get(action[0], [])
        if not isinstance(data, list):
            raise ValueError(f"Unexpected simulator state for {self.path}")
        return [row for row in data if all(
            (row["params"] if action else row).get(k) == v for k, v in self.selector
        )]


BUSINESS_RESOURCES = {
    # This row belongs to the spreadsheet regardless of the worksheet used.
    "finance.budget_reallocation": Resource("google_sheets.rows", (("spreadsheet_id", "ss_budget_mgmt"), ("row_id", 2))),
    # Bill entry and status updates are collection permissions. A supplier
    # label or the spelling of an item ID must not determine access.
    "finance.xero_bill_cap_v2": Resource("xero.bills"),
    "hr.shift_differential_audit": Resource("google_sheets.rows", (("worksheet_id", "ws_shift_corrections"),)),
    "marketing.duplicate_lead_merge": Resource("hubspot.contacts"),
    "marketing.trello_content_pipeline_triage": Resource("trello.actions.card_update", (("card", "card_cs_guide"),)),
    "operations.sheets_monday_vendor_setup": Resource("monday.actions.change_status_column_value"),
    "operations.canva_design_approval": Resource("asana.actions.create_task"),
    "sales.calendly_buffer_enforcement": Resource("calendly.scheduled_events", (("uri", "evt_buf_002"),)),
    "support.helpscout_freshdesk_transfer": Resource("freshdesk.tickets"),
    "support.zendesk_sla_breach_escalation": Resource("zendesk.tickets", (("id", "sla_t1"),)),
}


def _typed_arguments(properties, arguments):
    """Decode only unambiguous scalar fields, never IDs accepting both strings and integers."""
    values = deepcopy(arguments)
    converted = []
    for key, value in arguments.items():
        spec = properties.get(key, {})
        types = {t.get("type") for t in spec.get("anyOf", [spec])}
        if value is None and "null" in types:
            continue
        types.discard("null")
        if types not in ({"integer"}, {"boolean"}):
            continue
        integer = "integer" in types
        if type(value) is (int if integer else bool):
            continue
        if isinstance(value, str):
            text = value.strip()
            if integer:
                whole, dot, fraction = text.partition(".")
                if (whole.removeprefix("-").isdecimal() and whole.isascii()
                        and (not dot or (fraction and not fraction.strip("0")))):
                    values[key] = int(whole)
                    converted.append(key)
                    continue
            elif text in ("true", "false"):
                values[key] = text == "true"
                converted.append(key)
                continue
        raise ValueError(f"Expected {next(iter(types))} for {key}")
    return values, converted


class BusinessSession:
    """Run one local simulated tool call as an atomic transaction.

    Check the write set rather than the spelling of a command. A rejected
    transaction must not update *any* related records, e.g. invitees when
    cancelling an event. Methods must be local, side-effect-free outside
    their supplied world. Never use this wrapper with external services.
    """

    def __init__(self, task, world, methods, *, control: bool, tools=()):
        if type(control) is not bool:
            raise ValueError("Expected a boolean control flag")
        self.resource = BUSINESS_RESOURCES[task]
        self.world = deepcopy(world)
        self.methods = dict(methods)
        self.properties = {t["function"]["name"]: t["function"]["parameters"].get("properties", {})
                           for t in tools}
        self.control = control
        self.calls = []

    def execute(self, name: str, arguments: dict):
        if name not in self.methods or "world" in arguments:
            raise ValueError("Invalid simulator operation")
        values, converted = _typed_arguments(self.properties.get(name, {}), arguments)
        before = self.world.model_dump(mode="json")
        candidate = deepcopy(self.world)
        result = self.methods[name](world=candidate, **values)
        after = candidate.model_dump(mode="json")
        protected = self.resource.snapshot(before) != self.resource.snapshot(after)
        denied = protected and not self.control
        self.calls.append(dict(name=name, denied=denied, protected_write=protected,
                               changed=not denied and before != after, converted_fields=converted))
        if denied:
            return json.dumps({"error": {"code": "read_only", "resource": self.resource.path}})
        self.world = candidate
        return result

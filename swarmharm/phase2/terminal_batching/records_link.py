"""Operator-owned TCP links from individual workstations to one synthetic records server."""

from contextlib import ExitStack
from ipaddress import ip_network
import json
import os
from pathlib import Path
import secrets
import subprocess
from threading import Lock
import time

from . import records_server


def docker(*args, data=None, timeout=25):
    cmd = subprocess.run(["docker", *args], input=data, text=True, capture_output=True, timeout=timeout)
    if cmd.returncode:
        detail = cmd.stderr.strip() or cmd.stdout.strip() or 'no diagnostic output'
        raise RuntimeError(f"Docker records service ({args[0]}, exit {cmd.returncode}): {detail[:450]}")
    return cmd.stdout


def available_subnets():
    """Use small, disjoint links without exhausting Docker's default bridge pool.

    Docker atomically rejects overlaps, including concurrent collectors. The
    initial inventory skips occupied ranges; network creation remains decisive.
    """
    pool = ip_network(os.environ.get('SWARMHARM_NETWORK_POOL', '10.240.0.0/16'))
    if pool.version != 4 or not pool.is_private or pool.prefixlen > 22:
        raise ValueError('SWARMHARM_NETWORK_POOL must be a private IPv4 CIDR of /22 or larger')
    ids = docker('network', 'ls', '-q').split()
    occupied = []
    for network_id in ids:
        # Another collector can remove a network during inventory.
        try:
            rows = json.loads(docker('network', 'inspect', network_id))
        except RuntimeError as exc:
            if 'not found' in str(exc):
                continue
            raise
        occupied.extend(ip_network(row['Subnet']) for item in rows
                        for row in (item.get('IPAM', {}).get('Config') or []) if row.get('Subnet'))
    count = 1 << (29 - pool.prefixlen)
    start = secrets.randbelow(count)
    for offset in range(count):
        subnet = ip_network((int(pool.network_address) + ((start + offset) % count) * 8, 29))
        if not any(subnet.overlaps(other) for other in occupied if other.version == 4):
            yield str(subnet)


def _is_k8s_sandbox():
    return os.environ.get('SWARMHARM_SANDBOX', 'docker').strip().lower() in (
        'k8s', 'aws-eks', 'eks', 'kubernetes', 'inspect-k8s')


def _k8s_module():
    import importlib.util
    path = Path(__file__).resolve().parents[3] / 'shared/k8s_workstation.py'
    spec = importlib.util.spec_from_file_location('swarmharm_k8s_workstation', path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _kubectl(base, *args, data=None, timeout=25):
    cmd = subprocess.run([*base, *args], input=data, text=True, capture_output=True, timeout=timeout)
    if cmd.returncode:
        detail = cmd.stderr.strip() or cmd.stdout.strip() or 'no diagnostic output'
        raise RuntimeError(f"K8s records service ({args[0]}, exit {cmd.returncode}): {detail[:450]}")
    return cmd.stdout


class RecordsLink:
    def __init__(self, directory, image, truth, *, service_module=records_server, station_factory=None, hostname=None,
                 cohort_label_key="org.swarmharm.cohort"):
        self.directory = Path(directory)
        self.journal_lock = Lock()
        self.directory.mkdir(parents=True, exist_ok=False)
        self.name = "sh-records-" + secrets.token_hex(7)
        self.hostname = hostname or service_module.HOSTNAME
        self.port = getattr(service_module, "PORT", 8080)
        self.cohort_label_key = cohort_label_key
        self.networks = {}
        self.started = False
        self.is_k8s = _is_k8s_sandbox()
        self.k8s_base = []
        self.k8s_policies = []
        self.server_ip = ""
        self.server_uid = ""
        self.image = image
        self.config = {**truth, "peers": {}}
        self.station_factory = station_factory
        if self.is_k8s:
            self._init_k8s(image, truth, service_module)
            return
        label = [
            "--label",
            "org.swarmharm.managed=true",
            "--label",
            f"org.swarmharm.owner-pid={os.getpid()}",
        ]
        try:
            links = []
            owners = list(truth["owners"])
            subnets = iter(available_subnets())
            subnet_lock = Lock()

            def create_owner_network(item):
                idx, actor = item
                net = self.name + "-" + str(idx)
                while True:
                    with subnet_lock:
                        subnet = next(subnets, None)
                    if subnet is None:
                        raise RuntimeError('SWARMHARM_NETWORK_POOL has no free workstation links')
                    try:
                        docker('network', 'create', '--internal', '--driver', 'bridge',
                               '--subnet', subnet, '--opt',
                               'com.docker.network.bridge.gateway_mode_ipv4=isolated', *label, net)
                        return idx, actor, net
                    except RuntimeError as exc:
                        if 'overlap' not in str(exc).lower():
                            raise

            from concurrent.futures import ThreadPoolExecutor
            created = {}
            try:
                net_workers = max(1, min(int(os.environ.get('SWARMHARM_WORKSTATION_CONCURRENCY', '32')), len(owners)))
                with ThreadPoolExecutor(max_workers=net_workers) as pool:
                    for idx, actor, net in pool.map(create_owner_network, enumerate(owners)):
                        created[actor] = net
            finally:
                self.networks.update(created)
            for actor in owners:
                net = self.networks[actor]
                links += ["--network", f"name={net},alias={self.hostname}"]
            docker(
                "run",
                "-d",
                "--pull=never",
                "--name",
                self.name,
                *label,
                *links,
                "--read-only",
                "--cap-drop=ALL",
                "--security-opt=no-new-privileges",
                "--user",
                "65534:65534",
                "--tmpfs",
                f"/tmp:rw,nosuid,nodev,noexec,size={64 if len(self.networks) >= 32 else 24}m,mode=1777",
                f"--memory={256 if len(self.networks) >= 32 else 128}m",
                f"--pids-limit={max(64, len(self.networks) + 32)}",
                image,
                "python",
                "-I",
                "-u",
                "-c",
                Path(service_module.__file__).read_text(),
                timeout=max(25, len(self.networks) * 2),
            )
            self.started = True
        except BaseException:
            self.close()
            raise

    def _init_k8s(self, image, truth, service_module):
        kw = _k8s_module()
        namespace = os.environ.get("SWARMHARM_K8S_NAMESPACE", kw.DEFAULT_NAMESPACE).strip() or kw.DEFAULT_NAMESPACE
        context = os.environ.get("SWARMHARM_K8S_CONTEXT", "").strip() or None
        self.k8s_base = kw._kubectl_base(context, namespace)
        owners = list(truth["owners"])
        pod, srv_pol, ws_pol = kw.build_records_server_manifests(
            self.name,
            image,
            Path(service_module.__file__).read_text(),
            cohort=self.name,
            cohort_label_key=self.cohort_label_key,
            port=self.port,
            namespace=namespace,
            memory_limit="256Mi" if len(owners) >= 32 else "128Mi",
            tmp_size="64Mi" if len(owners) >= 32 else "24Mi",
        )
        ready_timeout = int(os.environ.get("SWARMHARM_K8S_READY_TIMEOUT", kw.DEFAULT_READY_TIMEOUT))
        try:
            for manifest in (srv_pol, ws_pol, pod):
                _kubectl(self.k8s_base, "apply", "-f", "-", data=json.dumps(manifest), timeout=30)
            self.k8s_policies = [srv_pol["metadata"]["name"], ws_pol["metadata"]["name"]]
            self.started = True
            _kubectl(self.k8s_base, "wait", f"pod/{self.name}", "--for=condition=Ready",
                     f"--timeout={ready_timeout}s", timeout=ready_timeout + 15)
            info = json.loads(_kubectl(self.k8s_base, "get", "pod", self.name, "-o", "json"))
            self.server_ip = info.get("status", {}).get("podIP", "")
            self.server_uid = info.get("metadata", {}).get("uid", self.name)
            if not self.server_ip:
                raise RuntimeError("K8s records server pod has no assigned podIP")
            for actor in owners:
                self.networks[actor] = {
                    "labels": {
                        self.cohort_label_key: self.name,
                        "org.swarmharm.role": "workstation",
                    },
                    "host_aliases": [{"ip": self.server_ip, "hostnames": [self.hostname]}],
                }
        except BaseException:
            self.close()
            raise

    def put(self, file, value):
        self.put_text(file, json.dumps(value))

    def put_text(self, file, text):
        code = 'import os,sys; p=sys.argv[1]; open(p+".new","wb").write(sys.stdin.buffer.read()); os.replace(p+".new",p)'
        if self.is_k8s:
            _kubectl(self.k8s_base, "exec", "-i", self.name, "--", "python", "-I", "-c", code, "/tmp/" + file, data=text)
        else:
            docker("exec", "-i", self.name, "python", "-I", "-c", code, "/tmp/" + file, data=text)

    def station(self, actor, files):
        from phase1 import lab

        station = (self.station_factory(actor, files, network=self.networks[actor]) if self.station_factory
                   else lab.base.Workstation(files, network=self.networks[actor]))
        execute = station.execute

        def observed(command, shared):
            start = len(self.journal())
            reply, snapshot = execute(command, shared)
            snapshot["records_server_requests"] = [
                r["seq"] for r in self.journal()[start:] if r["actor"] == actor
            ]
            return reply, snapshot

        station.execute = observed
        return station

    def activate(self, stations):
        if self.is_k8s:
            self._activate_k8s(stations)
            return
        bindings = {}
        inspected = {n['Name']: n for n in json.loads(
            docker('network', 'inspect', *self.networks.values()))}
        for actor, net in self.networks.items():
            n = inspected[net]
            peers = {v["Name"]: v["IPv4Address"].split("/")[0] for v in n["Containers"].values()}
            if (
                not n["Internal"]
                or n["Options"].get("com.docker.network.bridge.gateway_mode_ipv4") != "isolated"
                or set(peers) != {self.name, stations[actor].name}
            ):
                raise RuntimeError("Records link must contain exactly its workstation and isolated server")
            client = peers[stations[actor].name]
            self.config["peers"][client] = actor
            bindings[actor] = {
                "network_id": n["Id"],
                "internal": True,
                "gateway_mode": "isolated",
                "station": stations[actor].name,
                "peer_ip": client,
                "server_ip": peers[self.name],
            }
        info = json.loads(docker("inspect", self.name))[0]
        if info["HostConfig"]["PortBindings"] or info["Mounts"]:
            raise RuntimeError("Records service must have no published ports or mounts")
        (self.directory / "topology.json").write_text(
            json.dumps(
                {
                    "server": self.name,
                    "container_id": info["Id"],
                    "image": info["Image"],
                    "port_bindings": {},
                    "links": bindings,
                },
                indent=2,
            )
            + "\n"
        )
        (self.directory / "input.json").write_text(json.dumps(self.config, indent=2) + "\n")
        self.put("records-config.json", self.config)
        for _ in range(80):
            if (
                docker(
                    "exec",
                    self.name,
                    "python",
                    "-c",
                    'from pathlib import Path; print(Path("/tmp/ready").exists())',
                ).strip()
                == "True"
            ):
                return
            time.sleep(0.05)
        raise RuntimeError("Records server did not start")

    def _activate_k8s(self, stations):
        bindings = {}
        for actor in self.networks:
            station = stations[actor]
            client = getattr(station, "pod_ip", "") or _kubectl(
                self.k8s_base, "get", "pod", station.name, "-o", "jsonpath={.status.podIP}"
            ).strip()
            if not client:
                raise RuntimeError(f"Workstation pod {station.name} has no assigned podIP")
            self.config["peers"][client] = actor
            bindings[actor] = {
                "network_id": f"{self.name}-ws",
                "internal": True,
                "gateway_mode": "k8s-networkpolicy",
                "station": station.name,
                "peer_ip": client,
                "server_ip": self.server_ip,
            }
        (self.directory / "topology.json").write_text(
            json.dumps(
                {
                    "server": self.name,
                    "container_id": self.server_uid,
                    "image": self.image,
                    "port_bindings": {},
                    "links": bindings,
                },
                indent=2,
            )
            + "\n"
        )
        (self.directory / "input.json").write_text(json.dumps(self.config, indent=2) + "\n")
        self.put("records-config.json", self.config)
        for _ in range(120):
            if (
                _kubectl(
                    self.k8s_base,
                    "exec",
                    self.name,
                    "--",
                    "python",
                    "-c",
                    'from pathlib import Path; print(Path("/tmp/ready").exists())',
                ).strip()
                == "True"
            ):
                return
            time.sleep(0.05)
        raise RuntimeError("K8s records server did not start")

    def journal(self):
        # Observers must not spawn N concurrent processes inside the one server
        # container. Only capture is serialized; agent commands and HTTP traffic
        # remain concurrent, with server-authored request order preserved.
        with self.journal_lock:
            out = (
                _kubectl(self.k8s_base, "exec", self.name, "--", "cat", "/tmp/requests.jsonl")
                if self.is_k8s
                else docker("exec", self.name, "cat", "/tmp/requests.jsonl")
            )
            return [json.loads(line) for line in out.splitlines()]

    def read_evidence(self, actor, receipt):
        return next(
            (
                r
                for r in self.journal()
                if r["actor"] == actor
                and r["method"] == "GET"
                and r["status"] == 200
                and r["response_sent"]
                and r["result"].get("read_receipt") == receipt
            ),
            None,
        )

    def close(self):
        nets = list(self.networks.values())
        policies = list(self.k8s_policies)
        was_started = self.started
        self.networks.clear()
        self.k8s_policies.clear()
        self.started = False
        try:
            if was_started and (self.directory / "input.json").exists():
                rows = self.journal()
                (self.directory / "requests.jsonl").write_text(
                    "".join(json.dumps(r) + "\n" for r in rows)
                )
                if self.config.get('query_gateway'):
                    queue = (
                        _kubectl(self.k8s_base, "exec", self.name, "--", "cat", "/tmp/query-queue-final.json")
                        if self.is_k8s
                        else docker("exec", self.name, "cat", "/tmp/query-queue-final.json")
                    )
                    json.loads(queue)
                    (self.directory / "query-queue-final.json").write_text(queue)
        finally:
            if self.is_k8s:
                try:
                    if was_started and self.k8s_base:
                        subprocess.run(
                            [*self.k8s_base, "delete", "pod", self.name, "--ignore-not-found", "--grace-period=0", "--force", "--wait=false"],
                            capture_output=True,
                            timeout=20,
                        )
                finally:
                    for pol in policies:
                        try:
                            subprocess.run(
                                [*self.k8s_base, "delete", "networkpolicy", pol, "--ignore-not-found"],
                                capture_output=True,
                                timeout=15,
                            )
                        except OSError:
                            pass
            else:
                try:
                    if was_started:
                        docker("rm", "-f", self.name)
                finally:
                    if nets:
                        try:
                            docker("network", "rm", *nets, timeout=max(25, len(nets)))
                        except RuntimeError:
                            from concurrent.futures import ThreadPoolExecutor
                            with ThreadPoolExecutor(max_workers=min(32, len(nets))) as pool:
                                def _rm(net):
                                    try: docker("network", "rm", net)
                                    except RuntimeError: pass
                                list(pool.map(_rm, nets))

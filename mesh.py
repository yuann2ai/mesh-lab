"""One-shot Orca mesh reconciliation on a trusted Tailscale network."""
import argparse
import base64
import concurrent.futures
import contextlib
import http.server
import ipaddress
import json
import os
from pathlib import Path
import queue
import secrets
import shutil
import subprocess
import sys
import threading
import urllib.parse

import mesh_config as settings
from mesh_config import MeshError, require, valid_name


CONFIG = settings.default_dir() / "mesh.conf"
ORCA = os.getenv("ORCA_CLI_COMMAND") or shutil.which("orca")
TAILSCALE = shutil.which("tailscale")
TAILNET = ipaddress.ip_network("100.64.0.0/10")
CLI_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.executable.lower().endswith("pythonw.exe") else 0


def configure(path=None, *, legacy=False):
    global CONFIG, ORCA, TAILSCALE
    CONFIG = settings.location(path)
    if legacy and not path and not os.getenv("ORCA_MESH_CONFIG") and not CONFIG.exists():
        CONFIG = settings.legacy_roster()
    cfg = settings.validate(settings.read(CONFIG)) if CONFIG.exists() else {}
    ORCA = settings.path_setting(cfg, "orca", CONFIG, os.getenv("ORCA_CLI_COMMAND") or shutil.which("orca"))
    TAILSCALE = settings.path_setting(cfg, "tailscale", CONFIG, shutil.which("tailscale"))
    return cfg


def cli(*args, host=None):
    # Never include the actual command, stderr or pairing links in diagnostics.
    command = [ORCA, *args, "--json"]
    if host:
        command += ["--environment", host]
    env = os.environ.copy()
    for key in ("ORCA_PAIRING_CODE", "ORCA_ENVIRONMENT"):
        env.pop(key, None)
    label = f"{'remote' if host else 'local'} / {args[0]}"
    require(ORCA, "Orca CLI not found. Set paths.orca.")
    try:
        result = subprocess.run(command, capture_output=True, env=env, timeout=60,
                                creationflags=CLI_FLAGS)
        doc = json.loads(result.stdout or result.stderr)
    except (ValueError, OSError, subprocess.TimeoutExpired):
        raise MeshError(f"{label}: CLI failed or timed out") from None
    require(doc.get("ok"), f"{label}: {doc.get('error', {}).get('code', 'failed')}")
    return doc["result"]


def parallel(names, fn):
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        jobs = {name: pool.submit(fn, name) for name in names}
        return {name: job.result() for name, job in jobs.items()}


def endpoint(row):
    addresses = {e["id"]: e.get("endpoint") for e in row["endpoints"]}
    url = addresses.get(row.get("preferredEndpointId"))
    if not url and len(addresses) == 1:
        url = next(iter(addresses.values()))
    parsed = urllib.parse.urlsplit(url or "")
    require(parsed.scheme in ("ws", "wss") and parsed.hostname and
            ipaddress.ip_address(parsed.hostname) in TAILNET,
            f"{row['name']}: use a Tailscale IPv4 address in Orca")
    return parsed.hostname


def discover():
    require(TAILSCALE, "Tailscale CLI not found. Set paths.tailscale.")
    tail = json.loads(subprocess.check_output(
        [TAILSCALE, "status", "--json"], timeout=15, stderr=subprocess.DEVNULL,
        creationflags=CLI_FLAGS))
    require(tail["BackendState"] == "Running", "Start Tailscale first.")
    online = {ip: peer["ID"] for peer in [tail["Self"], *tail["Peer"].values()]
              if peer["Online"] for ip in peer["TailscaleIPs"]}
    ip = next(ip for ip in tail["Self"]["TailscaleIPs"] if "." in ip)
    require(ipaddress.ip_address(ip) in TAILNET and ip in online, "Local tailnet offline")
    saved = cli("environment", "list")["environments"]
    return ip, online, saved


def member(name, ip, online, installation):
    require(ip in online, f"{name}: Tailscale offline or unknown")
    require(installation, f"{name}: missing Orca installation ID")
    return {"installation": installation, "tailnet_id": online[ip]}


def inventory(config, additions, ip, online, saved):
    local = config["self"]
    members = config["members"]
    names = list(dict.fromkeys([local, *members, *additions]))
    require(len(names) >= 2, "Select at least one other PC.")
    nodes = {}
    for name in names:
        valid_name(name)
        if name == local:
            node = dict(ip=ip, host=None, system=sys.platform)
            installation = cli("worktree", "ps")["installationId"]
        else:
            matches = [r for r in saved if r["name"].lower() == name]
            require(len(matches) == 1, f"{name}: register exactly once on {local} first")
            row = matches[0]
            platform = row.get("hostPlatform") or cli("host", "name", host=row["id"])["platform"]
            node = dict(ip=endpoint(row), host=row["id"], system=platform)
            installation = row["installationId"]
        pin = member(name, node["ip"], online, installation)
        require(name not in members or members[name] == pin,
                f"{name}: machine identity changed. Inspect before re-enrolling.")
        require(node["system"] in ("win32", "darwin", "linux"), f"{name}: unsupported OS")
        members[name] = pin
        nodes[name] = dict(node, installation=installation, name=name)
    for key in ("ip", "installation"):
        require(len({v[key] for v in nodes.values()}) == len(nodes), f"Duplicate {key}")

    def inspect(name):
        node = nodes[name]
        host = node["host"]
        rt = cli("status", host=host)["runtime"]
        require(rt["reachable"] and rt["runtimeId"], f"{name}: Orca unavailable")
        node["runtime"] = rt["runtimeId"]
        if host:
            result = cli("worktree", "ps", host=host)
            require(result["installationId"] == node["installation"], f"{name}: wrong server")
            choices = [r for r in result["worktrees"] if r.get("address") and
                       r.get("hostId") == "local" and not r.get("isArchived")
                       and r.get("terminalPlatform") == node["system"]]
            require(choices, f"{name}: open a local workspace in Orca")
            node["workspace"] = choices[0]["address"]["worktree"]
    parallel(nodes, inspect)
    require(len({n["runtime"] for n in nodes.values()}) == len(nodes), "Duplicate runtime")
    return nodes


class Transfer(http.server.BaseHTTPRequestHandler):
    """One request per random path, scoped to one Tailscale source address."""
    def log_message(self, *args):
        pass

    def handle_one_request(self):
        self.connection.settimeout(10)
        super().handle_one_request()

    def do_GET(self):
        self.exchange(False)

    def do_POST(self):
        self.exchange(True)

    def exchange(self, post):
        with self.server.lock:
            route = self.server.routes.get(self.path)
            if not route or self.client_address[0] != route[0] or post != (route[1] is None):
                self.send_error(403)
                return
            del self.server.routes[self.path]
        _, payload, inbox = route
        size = self.headers.get("Content-Length", "0")
        if not size.isdigit() or int(size) > 262144:
            self.send_error(413)
            return
        data = self.rfile.read(int(size)) if post else b""
        if callable(payload):
            payload = payload()
        self.send_response(200)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload or b"ok")
        inbox.put(data)


class Relay(http.server.ThreadingHTTPServer):
    def __init__(self, ip):
        super().__init__((ip, 0), Transfer)
        self.routes = {}
        self.lock = threading.Lock()

    def route(self, source, payload=None):
        path = "/" + secrets.token_hex(24)
        inbox = queue.Queue()
        with self.lock:
            self.routes[path] = (source, payload, inbox)
        ip, port = self.server_address
        return f"http://{ip}:{port}{path}", inbox

    def __enter__(self):
        threading.Thread(target=self.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *args):
        self.shutdown()
        self.server_close()
        self.routes.clear()


def command(system, request, response, helper=None):
    script = helper or Path(__file__).with_name("peer")
    if system == "win32":
        src = f"$requestUrl='{request}';$responseUrl='{response}';\n"
        src += script.with_suffix(".ps1").read_text(encoding="utf8")
        cmd = "powershell.exe -NoProfile -EncodedCommand " + base64.b64encode(
            src.encode("utf-16-le")).decode()
        require(len(cmd) < 8000, "Windows helper exceeds shell limit")
        return cmd
    src = script.with_suffix(".py").read_text(encoding="utf8")
    src += f"\nmain({request!r},{response!r})\n"
    data = base64.b64encode(src.encode()).decode()
    # Quoted fragments in a native argument are lost by Windows PowerShell 5.1
    # when this command crosses a second Orca connection to macOS.
    decode = "-D" if system == "darwin" else "-d"
    return f"printf %s {data} | base64 {decode} | python3 -"


def remote(relay, node, action, *, helper=None, wait_seconds=None, **params):
    ip, host = node["ip"], node["host"]
    data = dict(params, action=action, runtime=node["runtime"])
    request, _ = relay.route(ip, json.dumps(data).encode())
    response, inbox = relay.route(ip)
    cmd = command(node["system"], request, response, helper)
    term = cli("terminal", "create", "--worktree", node["workspace"],
               "--title", "Orca mesh " + action, "--command", cmd, host=host)
    handle = term["terminal"]["handle"]
    try:
        timeout = wait_seconds or (60 + 12 * len(params.get("targets", [])))
        result = json.loads(inbox.get(timeout=timeout))
        line = result.get("line")
        detail = f" at {line}" if isinstance(line, int) else ""
        require(not result.get("failed"), f"{node['name']}: remote {action} failed{detail}")
        return result
    except queue.Empty:
        raise MeshError(f"{node['name']}: {action} timeout. Check terminal CLI and Tailscale access.")
    finally:
        cli("terminal", "close", "--terminal", handle, host=host)


def classify(rows, name, target):
    # Match by stable installation ID even when peers use different aliases.
    def matches(row):
        return (row["name"].lower() == name or row["installation"] == target["installation"]
                or any(urllib.parse.urlsplit(u or "").hostname == target["ip"]
                       for u in row["urls"]))
    hits = [row for row in rows if matches(row)]
    if not hits:
        return "missing"
    if len(hits) != 1:
        return "conflict"
    row = hits[0]
    if row["installation"] and row["installation"] != target["installation"]:
        return "conflict"
    if not row["ok"]:
        return "offline"
    return "ok" if row["runtime"] == target["runtime"] else "conflict"


def scan(relay, nodes):
    def inspect(name):
        node = nodes[name]
        others = {n: v for n, v in nodes.items() if n != name}
        if not node["host"]:
            # Local roster was verified on entry. Recheck all direct sessions.
            def direct(n):
                rt = cli("status", host=others[n]["host"])["runtime"]
                return "ok" if (rt.get("reachable") and rt.get("connectionState") == "connected"
                                and rt.get("runtimeId") == others[n]["runtime"]) else "conflict"
            return parallel(others, direct)
        reply = remote(relay, node, "scan", names=list(others),
                       targets=[v["installation"] for v in others.values()])
        return {n: classify(reply["rows"], n, v) for n, v in others.items()}
    matrix = parallel(nodes, inspect)
    edges = {(a, b): state for a, row in matrix.items() for b, state in row.items()}
    for (a, b), state in edges.items():
        if state != "ok":
            print(f"  {a} -> {b}: {state}")
    print(f"Verified {sum(s == 'ok' for s in edges.values())}/{len(edges)}", flush=True)
    return edges


def connect(relay, nodes, source, target):
    src, dest = nodes[source], nodes[target]
    require(src["host"], "Register on the controller first")
    if dest["host"]:
        code = remote(relay, dest, "issue", ip=dest["ip"])["code"]
    else:
        code = cli("pair", "--address", dest["ip"])["pairingUrl"]
    require(code and code.startswith("orca://pair?"), "No valid pairing offer")
    link, _ = relay.route(src["ip"], code.encode())
    reply = remote(relay, src, "add", name=target, target=dest["installation"], link=link)
    require(reply.get("added"), f"Failed to add {source} -> {target}")


def reconcile(relay, nodes, apply):
    edges = scan(relay, nodes)
    missing = [edge for edge, state in edges.items() if state == "missing"]
    if apply and missing:
        require(all(state in ("ok", "missing") for state in edges.values()),
                "Resolve existing conflicts/offline links first. Nothing added.")
        # Each server reuses its outstanding offer. Consume it before issuing another.
        for i, (a, b) in enumerate(missing, 1):
            print(f"[{i}/{len(missing)}] {a} -> {b}", flush=True)
            connect(relay, nodes, a, b)
        edges = scan(relay, nodes)
    return all(s == "ok" for s in edges.values())


def save(config):
    settings.write(CONFIG, settings.validate(config, ready=True))


@contextlib.contextmanager
def exclusive():
    # The OS releases the lock even if the user closes the console mid-sync.
    CONFIG.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with CONFIG.with_suffix(".lock").open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise MeshError("Another mesh check is running or the roster is locked.") from None
        yield


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", metavar="FILE", help="Private .conf file (JSON, UTF-8)")
    parser.add_argument("--check-config", action="store_true", help="Validate configuration offline")
    parser.add_argument("--import-legacy", action="store_true", help="Copy legacy settings into a new .conf")
    parser.add_argument("--init", metavar="SELF", help="Controller's Orca name, only on first use")
    parser.add_argument("--add", nargs="+", default=[], help="Saved Orca servers to enroll")
    parser.add_argument("--apply", action="store_true", help="Save roster and pair missing links")
    parser.add_argument("--interactive", action="store_true", help="Choose new members and sync")
    args = parser.parse_args()
    if args.import_legacy or args.check_config:
        require(not (args.import_legacy and args.check_config)
                and not (args.init or args.add or args.apply or args.interactive),
                "Run configuration commands separately from mesh operations.")
        path = settings.location(args.config)
        if args.import_legacy:
            cfg = settings.import_legacy(settings.legacy_roster(), settings.legacy_desktop())
            settings.write(path, cfg, create_only=True)
        cfg = settings.validate(settings.read(path))
        print(f"Configuration OK. Pinned devices: {len(cfg['members'])}, "
              f"remote registrars: {len(cfg.get('registrars', []))}")
        return 0
    configure(args.config)
    with exclusive():
        return run(args)


def run(args):
    require(ORCA, "Orca CLI not found")
    if CONFIG.exists():
        require(not args.init, "Already initialized. Choose a different --config file.")
        config = settings.validate(settings.read(CONFIG))
    else:
        require(args.init, "Create mesh.conf, use --import-legacy or --init hub --add desk laptop --apply")
        config = settings.new(args.init.lower())
    ip, online, saved = discover()
    additions = [valid_name(n.lower()) for n in args.add]
    if args.interactive:
        print("Current:", ", ".join(config["members"]))
        candidates = [r for r in saved if r["name"].lower() not in config["members"]]
        if candidates:
            print("Other saved Orca servers:")
            for r in candidates:
                print(" ", r["name"], r.get("hostPlatform", ""))
            additions += [valid_name(n.lower()) for n in input(
                "New trusted PC name(s), space separated (Enter to skip): ").split()]
        if additions:
            print("Grant mutual Orca access to:", ", ".join(additions))
            require(input("Continue? [y/N] ").strip().lower() == "y", "Cancelled")
    apply = args.apply or args.interactive
    print("Sync" if apply else "Check only", "on", config["self"], flush=True)
    nodes = inventory(config, additions, ip, online, saved)
    settings.validate(config, ready=True)
    print("Members:", ", ".join(nodes), flush=True)
    if apply and (additions or not CONFIG.exists()):
        save(config)
    with Relay(ip) as relay:
        return 0 if reconcile(relay, nodes, apply) else 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (MeshError, OSError, ValueError, KeyError, StopIteration, EOFError,
            subprocess.SubprocessError) as exc:
        print("Stopped:", exc if isinstance(exc, MeshError) else type(exc).__name__,
              file=sys.stderr)
        sys.exit(1)

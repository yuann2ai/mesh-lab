"""Application process attached to the controller's Orca Mesh tray."""
import http.server
import ipaddress
import json
import os
from pathlib import Path
import re
import sys
import threading
import time
import urllib.parse

ROOT = Path(__file__).resolve().parent
if not (ROOT / "mesh.py").is_file():
    sys.path.insert(0, str(ROOT.parent))
import mesh
import mesh_config as settings
import enrollment as enroll

STATE = ROOT / "pending.json"
DISPLAY = ROOT / "status.json"
DIGEST = re.compile("[0-9a-f]{64}")
INTERVAL = 30
EXPIRES = 105


class Reports:
    def __init__(self, sources):
        self.allowed = {obj["ip"]: (name, obj["fingerprint"]) for name, obj in sources.items()}
        self.lock = threading.Lock()
        self.seen = {}

    def accept(self, ip, obj):
        # An alert can never grant access. Re-read the actual registration
        # on the original, pinned Orca server before any change.
        if ip not in self.allowed or not isinstance(obj, dict):
            return False
        name, fingerprint = self.allowed[ip]
        ids = obj.get("ids")
        if (obj.get("v") != 1 or obj.get("origin") != fingerprint or
                not isinstance(ids, list) or len(ids) > 256 or
                not all(isinstance(k, str) and DIGEST.fullmatch(k) for k in ids)):
            return False
        with self.lock:
            self.seen[name] = (time.monotonic(), frozenset(ids))
        return True

    def snapshot(self):
        with self.lock:
            return {name: ids for name, (at, ids) in self.seen.items()
                    if time.monotonic() - at < EXPIRES}


class Receiver(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if self.path != "/v1/seen" or not 1 <= length <= 20000:
                self.send_error(400)
                return
            report = json.loads(self.rfile.read(length))
            accepted = self.server.reports.accept(self.client_address[0], report)
        except (ValueError, OSError):
            accepted = False
        self.send_response(200 if accepted else 403)
        self.send_header("Content-Length", "0")
        self.end_headers()


class Listener(http.server.ThreadingHTTPServer):
    allow_reuse_address = False

    def verify_request(self, request, addr):
        request.settimeout(5)
        return addr[0] in self.reports.allowed

    def handle_error(self, request, client_address):
        # Do not persist any HTTP data or peer network information.
        pass


def find_new(config, saved, reports):
    # The local registration always wins when two PCs report one new member.
    known = {enroll.digest(p["installation"]) for p in config["members"].values()}
    candidates = {}
    for r in saved:
        if r.get("installationId"):
            key = enroll.digest(r["installationId"])
            if key not in known:
                candidates[key] = config["self"]
    for name, ids in sorted(reports.items()):
        for key in sorted(ids - known):
            candidates.setdefault(key, name)
    return candidates


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


class Controller:
    def __init__(self, options):
        self.options = options
        endpoint = urllib.parse.urlsplit(options["controller"])
        self.address = endpoint.hostname
        self.port = endpoint.port
        mesh.require(ipaddress.ip_address(self.address) in mesh.TAILNET, "controller address")
        self.reports = Reports(options["sources"])
        self.listener = None
        self.quit = threading.Event()
        self.wake = threading.Event()
        self.paused = False
        self.count = 0
        self.pending = 0
        self.cooldowns = {}
        self.backoff = 0
        self.skip_until = 0
        self.local_ready = False

    def running(self):
        return not self.quit.is_set() and not self.paused

    def signal(self, line):
        if line == "quit":
            self.quit.set()
        elif line == "pause":
            self.paused = True
        elif line == "resume":
            self.paused = False
            self.cooldowns.clear()
            self.skip_until = 0
        self.wake.set()

    def watch_parent(self):
        try:
            for line in sys.stdin:
                self.signal(line.strip())
                if self.quit.is_set():
                    return
        finally:
            self.signal("quit")

    def show(self, label):
        peers = sorted(self.reports.snapshot())
        enroll.store(DISPLAY, dict(text=label, active=peers, members=self.count,
                                   pending=self.pending, local=self.local_ready,
                                   paused=self.paused, updated=int(time.time())))

    def listen(self):
        if self.listener is None:
            srv = Listener((self.address, self.port), Receiver)
            srv.reports = self.reports
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            self.listener = srv

    def close(self):
        if self.listener:
            self.listener.shutdown()
            self.listener.server_close()
            self.listener = None

    def check_config(self, cfg):
        self_name = cfg["self"]
        pins = cfg["members"]
        mesh.require(self_name == self.options["name"] and
                     enroll.digest(pins[self_name]["installation"]) == self.options["fingerprint"],
                     "wrong controller")
        if "registrars" in cfg:
            mesh.require(set(cfg["registrars"]) == set(self.options["sources"]) and
                         cfg.get("report_port", 47833) == self.port,
                         "Desktop package and local configuration differ. Rebuild the package.")
        for name, original in self.options["sources"].items():
            mesh.require(enroll.digest(pins[name]["installation"]) == original["fingerprint"],
                         "source changed")
        mesh.require(len({p["installation"] for p in pins.values()}) == len(pins), "duplicate ID")
        self.count = len(pins)

    def candidate(self, key, origin, config, ip, online, saved):
        source = None
        if origin == config["self"]:
            rows = saved
        else:
            source = enroll.verified_node(config, origin, ip, online, saved)
            mesh.require(source["ip"] == self.options["sources"][origin]["ip"], "address changed")
            with mesh.Relay(ip) as relay:
                rows = enroll.relay_rows(relay, source)
        (row,) = [r for r in rows if r.get("installationId") and
                  enroll.digest(r["installationId"]) == key]
        # Do not contact non-Tailscale endpoints on receipt of an alert.
        mesh.require(mesh.endpoint(row) in online, "pending new device")
        if source:
            with mesh.Relay(ip) as relay:
                row = enroll.resolve(relay, source, row)
        elif not row.get("hostPlatform"):
            row["hostPlatform"] = mesh.cli("host", "name", host=row["id"])["platform"]
        return enroll.admit(config, row, source, ip, online, saved, self.running)

    def restore(self, config):
        state = read_json(STATE) if STATE.exists() else {"pending": [], "completed": 0}
        # Restore the roster only if an interrupted new enrollment is verified
        # and the exact previous roster is still in place.
        if state.get("admitting"):
            name, pin = state["admitting"]
            members = config["members"]
            if name not in members:
                mesh.require(state["prior"] == enroll.digest(json.dumps(members, sort_keys=True)),
                             "roster changed")
                members[name] = pin
                mesh.save(config)
            mesh.require(members[name] == pin, "pin mismatch")
            state.pop("admitting")
            state.pop("prior")
            enroll.store(STATE, state)
        return enroll.read_state(STATE, config)

    def persist(self, before, updated, name, state):
        mesh.require(read_json(mesh.CONFIG) == before, "user roster changed")
        state["admitting"] = [name, updated["members"][name]]
        state["prior"] = enroll.digest(json.dumps(before["members"], sort_keys=True))
        state["pending"].extend(enroll.plan(updated, name))
        enroll.store(STATE, state)
        mesh.save(updated)
        state.pop("admitting")
        state.pop("prior")
        enroll.store(STATE, state)
        self.pending = len(state["pending"])
        self.count = len(updated["members"])

    def sync(self, config, state, ip, online, saved):
        pending = state["pending"]
        needed = set(n for pair in pending for n in pair)
        ready = [n for n in needed if config["members"][n]["tailnet_id"] in online.values()]

        def inspect(n):
            try:
                return enroll.verified_node(config, n, ip, online, saved)
            except (mesh.MeshError, KeyError, ValueError):
                return None

        nodes = {k: v for k, v in mesh.parallel(ready, inspect).items() if v}
        mesh.require(len({v["runtime"] for v in nodes.values()}) == len(nodes), "duplicate")
        if not any(a in nodes and b in nodes for a, b in pending):
            return

        def checkpoint():
            self.pending = len(pending)
            state["completed"] += 1
            enroll.store(STATE, state)
            self.show(f"Pairing / {self.pending} links left")

        self.show(f"Checking / {len(pending)} links left")
        with mesh.Relay(ip) as relay:
            enroll.sync(relay, nodes, pending, checkpoint, self.running)

    def tick(self):
        if self.paused:
            self.close()
            self.show("Paused")
            return
        with mesh.exclusive():
            cfg = settings.validate(settings.read(mesh.CONFIG), ready=True)
            self.check_config(cfg)
            ip, online, saved = mesh.discover()
            mesh.require(ip == self.address and cfg["members"][cfg["self"]]["tailnet_id"] == online[ip],
                         "controller changed")
            if not self.local_ready:
                enroll.verified_node(cfg, cfg["self"], ip, online, saved)
                self.local_ready = True
            self.listen()
            state = self.restore(cfg)
            self.pending = len(state["pending"])
            seen = self.reports.snapshot()
            incoming = find_new(cfg, saved, seen)
            for key, origin in incoming.items():
                if self.cooldowns.get((key, origin), 0) > time.monotonic():
                    continue
                if not self.running():
                    return
                self.show(f"Checking registration / {origin}")
                try:
                    enroll.verified_node(cfg, cfg["self"], ip, online, saved)
                    updated, name = self.candidate(key, origin, cfg, ip, online, saved)
                except (mesh.MeshError, OSError, ValueError, KeyError, TypeError, StopIteration):
                    self.cooldowns[(key, origin)] = time.monotonic() + 300
                    self.show(f"Registration pending / {origin}")
                    return
                self.persist(cfg, updated, name, state)
                cfg = updated
                saved = mesh.cli("environment", "list")["environments"]
                self.skip_until = 0
                self.backoff = 0
                break
            if not self.running():
                return
            if state["pending"] and time.monotonic() >= self.skip_until:
                self.backoff = min(600, max(30, self.backoff * 2))
                self.skip_until = time.monotonic() + self.backoff
                enroll.verified_node(cfg, cfg["self"], ip, online, saved)
                self.sync(cfg, state, ip, online, saved)
            if state["pending"]:
                self.show(f"Waiting / {len(state['pending'])} links left")
            elif any((k, s) in self.cooldowns for k, s in incoming.items()):
                self.show("Registration needs review")
            else:
                self.backoff = 0
                self.show(f"Monitoring {len(seen)+1}/{len(self.options['sources'])+1}  |  {self.count} PCs")

    def run(self):
        threading.Thread(target=self.watch_parent, daemon=True).start()
        try:
            while not self.quit.is_set():
                self.wake.clear()
                try:
                    self.tick()
                except Exception as error:
                    self.local_ready = False
                    self.show("Check connections / " + type(error).__name__)
                self.wake.wait(INTERVAL)
        finally:
            self.close()
            self.show("Stopped")


if __name__ == "__main__":
    # pythonw has no console. The tray parent supplies a pipe to stdin.
    if sys.stdin is None:
        sys.stdin = os.fdopen(0, "r")
    local = ROOT / "desktop.conf"
    options = settings.read(local if local.exists() else ROOT / "desktop.json")
    mesh.configure(options.get("config_file"), legacy=not local.exists())
    Controller(options).run()

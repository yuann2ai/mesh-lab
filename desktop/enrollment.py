"""Enrollment transaction for registrations made on trusted desktops."""
import copy
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import tempfile
import urllib.parse

import mesh

HERE = Path(__file__).resolve().parent
REGISTRAR = HERE / "registrar"
SYSTEMS = ("win32", "darwin", "linux")


def digest(value):
    return hashlib.sha256(value.encode("utf8")).hexdigest()


def store(path, document):
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent,
                                     prefix="mesh-", suffix=".tmp", delete=False) as fp:
        json.dump(document, fp, indent=2)
        fp.flush()
        os.fsync(fp.fileno())
    os.replace(fp.name, path)


def relay_rows(relay, source):
    return mesh.remote(relay, source, "registrations", helper=REGISTRAR)["rows"]


def resolve(relay, source, row):
    # Older versions omit hostPlatform or keep a stale runtime ID in their store.
    live = mesh.remote(relay, source, "details", helper=REGISTRAR, id=row["id"])
    mesh.require(live["installationId"] == row["installationId"] and
                 live.get("hostPlatform") in SYSTEMS and live.get("runtimeId"), "identity")
    return dict(row, hostPlatform=live["hostPlatform"], runtimeId=live["runtimeId"])


def forward(relay, source, row, *, probe=False):
    """Only the registering PC can reach a new server at first.

    A child terminal sends its response directly to a one-use controller URL
    scoped to the new PC. Its parent closes that exact handle on acknowledgement.
    No pairing link is printed in a terminal or passed to the registrar.
    """
    ip = mesh.endpoint(row)
    expected = row["runtimeId"]
    mesh.require(expected and row["hostPlatform"] in SYSTEMS, "unsupported")
    args = dict(runtime=expected, action="issue", ip=ip)
    if probe:
        args = dict(runtime=expected, action="scan", targets=[], names=[])
    request, _ = relay.route(ip, json.dumps(args).encode())
    response, result = relay.route(ip)
    received = []

    def confirm():
        try:
            received.append(json.loads(result.get(timeout=55)))
        except (queue.Empty, ValueError):
            return b"timeout"
        return b"ok"

    ack, _ = relay.route(source["ip"], confirm)
    command = mesh.command(row["hostPlatform"], request, response)
    answer = mesh.remote(relay, source, "forward", helper=REGISTRAR, wait_seconds=160,
                         id=row["id"], platform=row["hostPlatform"], cmd=command,
                         expected=expected, installation=row["installationId"], ack=ack)
    mesh.require(answer.get("done") and len(received) == 1 and not received[0].get("failed"),
                 "introduction failed")
    if probe:
        return "rows" in received[0]
    code = received[0].get("code")
    mesh.require(isinstance(code, str) and code.startswith("orca://pair?"), "no offer")
    return code


def verified_node(config, name, address, online, saved):
    # Inspect the requested machine alone. A sleeping third PC must not block it.
    roster = config["members"]
    self_name = config["self"]
    if name == self_name:
        identity = mesh.cli("worktree", "ps", "--limit", "1")["installationId"]
        mesh.require(roster[name] == mesh.member(name, address, online, identity),
                     "controller identity")
        rt = mesh.cli("status")["runtime"]
        mesh.require(rt["reachable"] and rt["runtimeId"], "offline")
        return dict(ip=address, host=None, installation=identity, runtime=rt["runtimeId"],
                    system="win32", name=name)
    subset = {"self": self_name, "members": {k: roster[k] for k in (self_name, name)}}
    return mesh.inventory(subset, [], address, online, saved)[name]


def validate_candidate(row, roster, online, saved, remote):
    name = mesh.valid_name(row["name"].lower())
    installation = row["installationId"]
    mesh.require(isinstance(installation, str) and re.fullmatch(r"[0-9a-fA-F-]{32,40}", installation)
                 and row.get("hostPlatform") in SYSTEMS, "unsupported")
    ip = mesh.endpoint(row)
    pin = mesh.member(name, ip, online, installation)
    mesh.require(name not in roster and
                 all(installation != p["installation"] and pin["tailnet_id"] != p["tailnet_id"]
                     for p in roster.values()), "identity conflict")
    for old in saved:
        if not remote and old["id"] == row["id"]:
            continue
        endpoints = [urllib.parse.urlsplit(e.get("endpoint") or "").hostname
                     for e in old.get("endpoints", [])]
        mesh.require(old["name"].lower() != name and installation != old.get("installationId")
                     and ip not in endpoints, "already registered or conflicting")
    return name, pin


def admit(config, row, source, address, online, saved, active):
    """Verify before adding the initial link, then check the actual destination."""
    name, pin = validate_candidate(row, config["members"], online, saved, bool(source))
    if source:
        with mesh.Relay(address) as relay:
            code = forward(relay, source, row)
        current = mesh.cli("environment", "list")["environments"]
        validate_candidate(row, config["members"], online, current, True)
        mesh.require(active(), "paused")
        mesh.cli("environment", "add", "--name", name, "--pairing-code", code)
        saved = mesh.cli("environment", "list")["environments"]
    updated = copy.deepcopy(config)
    updated["members"][name] = pin
    verified_node(updated, name, address, online, saved)
    return updated, name


def plan(config, added):
    # A new enrollment never resurrects an old deliberately removed grant.
    return [[src, dest] for src in config["members"] for dest in config["members"]
            if src != dest and added in (src, dest) and src != config["self"]]


def verify_edges(relay, nodes, pending):
    groups = {}
    for a, b in pending:
        if a in nodes and b in nodes:
            groups.setdefault(a, []).append(b)

    def scan(name):
        names = groups[name]
        rows = mesh.remote(relay, nodes[name], "scan", names=names,
                           targets=[nodes[n]["installation"] for n in names])["rows"]
        return {n: mesh.classify(rows, n, nodes[n]) for n in names}

    replies = mesh.parallel(groups, scan)
    return {(a, b): state for a, group in replies.items() for b, state in group.items()}


def sync(relay, nodes, pending, checkpoint, active):
    """Persist progress after each verified link, including pre-existing aliases."""
    states = verify_edges(relay, nodes, pending)
    mesh.require(all(s in ("missing", "ok") for s in states.values()), "conflict or offline")
    for edge in pending[:]:
        if not active():
            break
        a, b = edge
        state = states.get((a, b))
        if state is None:
            continue
        if state == "missing":
            mesh.connect(relay, nodes, a, b)
            after = verify_edges(relay, nodes, [edge])
            mesh.require(after.get((a, b)) == "ok", "verification failed")
        pending.remove(edge)
        checkpoint()


def read_state(path, config):
    if not path.exists():
        return {"pending": [], "completed": 0}
    data = json.loads(path.read_text(encoding="utf-8"))
    for a, b in data["pending"]:
        mesh.require(a != b and a in config["members"] and b in config["members"] and
                     a != config["self"], "review enrollment state")
    return data

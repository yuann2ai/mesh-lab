"""Run only in a terminal on the PC where the new registration was observed."""
import json
import os
import subprocess
import urllib.request


def cli(*args):
    r = subprocess.run([os.getenv("ORCA_CLI_COMMAND") or "orca", *args, "--json"],
                       capture_output=True, timeout=40)
    return json.loads(r.stdout)["result"]


def execute(p, web):
    if cli("status")["runtime"]["runtimeId"] != p["runtime"]:
        raise ValueError()
    rows = cli("environment", "list")["environments"]
    if p["action"] == "registrations":
        fields = ["id", "name", "installationId", "hostPlatform", "preferredEndpointId", "runtimeId"]
        return {"rows": [dict({k: row.get(k) for k in fields}, endpoints=[
            {"id": e["id"], "endpoint": e.get("endpoint")} for e in row["endpoints"]])
            for row in rows]}
    if p["action"] == "details":
        dest = ["--environment", p["id"]]
        folders = cli("worktree", "ps", *dest)
        local = next(w for w in folders["worktrees"] if w["hostId"] == "local"
                     and w.get("address") and not w.get("isArchived"))
        return {"hostPlatform": local["terminalPlatform"], "installationId": folders["installationId"],
                "runtimeId": cli("status", *dest)["runtime"]["runtimeId"]}
    if p["action"] != "forward":
        raise ValueError()
    (entry,) = [r for r in rows if r["id"] == p["id"] and r.get("installationId") == p["installation"]]
    dest = ["--environment", entry["id"]]
    folders = cli("worktree", "ps", *dest)
    if folders["installationId"] != p["installation"]:
        raise ValueError()
    w = next(r for r in folders["worktrees"] if r.get("address") and r["hostId"] == "local"
             and not r.get("isArchived") and r["terminalPlatform"] == p["platform"])
    rt = cli("status", *dest)["runtime"]
    if not rt["reachable"] or rt["runtimeId"] != p["expected"]:
        raise ValueError()
    term = cli("terminal", "create", *dest, "--worktree", w["address"]["worktree"],
               "--title", "Orca mesh introduction", "--command", p["cmd"])
    h = term["terminal"]["handle"]
    try:
        return {"done": web.open(p["ack"], timeout=65).read() == b"ok"}
    finally:
        cli("terminal", "close", *dest, "--terminal", h)


def main(request_url, response_url):
    for key in ("ORCA_PAIRING_CODE", "ORCA_ENVIRONMENT"):
        os.environ.pop(key, None)
    web = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        data = execute(json.load(web.open(request_url, timeout=10)), web)
    except Exception:
        data = {"failed": True}
    web.open(response_url, json.dumps(data).encode(), timeout=12).read()

"""Remote macOS/Linux helper. URLs supplied by the launcher in memory."""
import json
import os
import subprocess
import urllib.request


def run(*args):
    cli = os.environ.get("ORCA_CLI_COMMAND") or "orca"
    proc = subprocess.run([cli, *args, "--json"], capture_output=True, timeout=45)
    return json.loads(proc.stdout or proc.stderr)


def perform(p, web):
    if run("status")["result"]["runtime"]["runtimeId"] != p["runtime"]:
        raise ValueError("Wrong runtime")
    if p["action"] == "issue":
        return {"code": run("pair", "--address", p["ip"])["result"]["pairingUrl"]}
    rows = run("environment", "list")["result"]["environments"]
    if p["action"] == "add":
        if any(r["name"].lower() == p["name"] or r.get("installationId") == p["target"]
               for r in rows):
            raise ValueError("Already registered")
        code = web.open(p["link"], timeout=15).read().decode()
        return {"added": run("environment", "add", "--name", p["name"],
                             "--pairing-code", code)["ok"]}
    if p["action"] != "scan":
        raise ValueError("Invalid action")
    found = []
    for r in rows:
        v = {}
        if r.get("installationId") in p["targets"] or r["name"].lower() in p["names"]:
            v = run("status", "--environment", r["id"]).get("result", {}).get("runtime", {})
        found.append(dict(name=r["name"], installation=r.get("installationId"),
                          runtime=v.get("runtimeId"),
                          ok=bool(v.get("reachable") and v.get("connectionState") == "connected"),
                          urls=[e.get("endpoint") for e in r["endpoints"]]))
    return {"rows": found}


def main(request_url, response_url):
    for key in ("ORCA_ENVIRONMENT", "ORCA_PAIRING_CODE"):
        os.environ.pop(key, None)
    web = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        result = perform(json.load(web.open(request_url, timeout=15)), web)
    except Exception:
        result = {"failed": True}
    web.open(response_url, json.dumps(result).encode(), timeout=15).read()

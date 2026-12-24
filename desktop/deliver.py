"""One-time desktop app distribution to an explicitly named, already pinned peer."""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import re
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import mesh
import mesh_config as config
from enrollment import digest, verified_node
from prepare import staging_path

def win_script(body):
    lines = [s.strip() for s in body.splitlines() if s.strip() and not s.lstrip().startswith("#")]
    return "; ".join(lines).replace("{; ", "{ ")


def mac_script(source, target):
    src = ("import hashlib, urllib.request\n"
           "web=urllib.request.build_opener(urllib.request.ProxyHandler({}))\n"
           f"data=web.open('{source}',timeout=10).read()\n"
           f"if hashlib.sha256(data).hexdigest()=='{target}': exec(compile(data,'OrcaMeshSetup','exec'))\n")
    return "printf %s "+base64.b64encode(src.encode()).decode()+" | base64 -D | python3 -"


def validate_target(roster, name):
    config.validate(roster, ready=True)
    mesh.require(name in roster.get("registrars", []),
                 "Choose a pinned remote registrar listed in mesh.conf.")


def template(node, root, relay, action, roster):
    windows=node["system"]=="win32"
    file = HERE / ("setup_windows.ps1" if windows else "setup_mac.py")
    body = file.read_text(encoding="utf-8")
    dest, inbox = relay.route(node["ip"])
    folder = root / "build" / node["name"]
    raw = (folder / ("OrcaMesh.exe" if windows else "OrcaMesh.m")).read_bytes()
    link, _ = relay.route(node["ip"],raw)
    settings = config.read(folder / "desktop.conf")
    options = config.read(root / "build" / roster["self"] / "desktop.conf")
    mesh.require(settings["fingerprint"] == digest(node["installation"]) and
                 settings["name"] == node["name"] and
                 options["fingerprint"] == digest(roster["members"][roster["self"]]["installation"]) and
                 settings["controller"] == options["controller"] and
                 set(options["sources"]) == set(roster["registrars"]),
                 "Stale desktop package. Rebuild from the current local configuration.")
    settings["baseline"] = [digest(pin["installation"]) for name,pin in roster["members"].items()
                            if name != node["name"]]
    # Pass a short-lived URL instead of embedding the entire settings file in
    # terminal history. The relay accepts just one request from the pinned IP.
    config_url, _ = relay.route(node["ip"], json.dumps(settings).encode())
    body = body.replace("__TARGET__",dest).replace("__ACTION__",action)
    body = body.replace("__BINARY__",link).replace("__DIGEST__",hashlib.sha256(raw).hexdigest())
    body = body.replace("__CONFIG_URL__",config_url)
    body = body.replace("__ORIGIN__",digest(node["installation"]))
    if windows:
        return win_script(body), None
    command_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()
    path, _ = relay.route(node["ip"], body.encode("utf-8"))
    return mac_script(path,command_hash), inbox


def read_summary(node, handle):
    deadline = time.monotonic()+60
    while time.monotonic()<deadline:
        time.sleep(1.4)
        result=mesh.cli("terminal","read","--terminal",handle,"--limit","90",host=node["host"])
        tail="".join(s.strip() for s in result["terminal"]["tail"])
        matches=re.findall(r'OrcaMeshResult\s*(\{[^{}]*"ok"[^{}]*\})',tail)
        if matches:
            return json.loads(matches[-1])
    raise mesh.MeshError("Review setup output")


def launch(node, root):
    # Let the one-use setup shell exit normally. Explicitly closing a live
    # integrated terminal also closes the application that it just launched.
    hashvalue=hashlib.sha256((root/"OrcaMesh.exe").read_bytes()).hexdigest()
    body=("$dir=Join-Path $env:LOCALAPPDATA OrcaMesh; $app=Join-Path $dir OrcaMesh.exe; "
          "if ((Get-FileHash -LiteralPath $app).Hash -eq '"+hashvalue+"' -and "
          "!(Get-Process -Name OrcaMesh -ErrorAction SilentlyContinue)){ "
          "Start-Process -FilePath $app -WorkingDirectory $dir -WindowStyle Hidden }; exit")
    created=mesh.cli("terminal","create","--worktree",node["workspace"],"--title","Orca Mesh app start",
                     "--command",body,"--shell","powershell.exe",host=node["host"])["terminal"]
    for _ in range(8):
        time.sleep(2)
        terms=mesh.cli("terminal","list","--worktree",node["workspace"],host=node["host"])["terminals"]
        # Orca can replace the live handle with an exited row in the same tab.
        matching=[t for t in terms if t.get("tabId")==created["tabId"]]
        if not matching:
            return
        if (len(matching)==1 and matching[0].get("title")=="Orca Mesh app start"
                and matching[0].get("verdict")=="exited" and not matching[0].get("connected")
                and not matching[0].get("writable")):
            mesh.cli("terminal","close","--terminal",matching[0]["handle"],"--tab",host=node["host"])
            return
    raise mesh.MeshError("Review launch terminal")


def verify_copy(node, root):
    exe = hashlib.sha256((root/"OrcaMesh.exe").read_bytes()).hexdigest()
    fingerprint = digest(node["installation"])
    cmd = ("$d=Join-Path $env:LOCALAPPDATA OrcaMesh; $f=Join-Path $d OrcaMesh.exe; "
           "$c=Join-Path $d desktop.conf; $r=@{ok=$false}; "
           "if((Test-Path -LiteralPath $f) -and (Test-Path -LiteralPath $c)){ "
           "$config=Get-Content -Raw -LiteralPath $c|ConvertFrom-Json; "
           "$r.verified=((Get-FileHash -LiteralPath $f).Hash -eq '"+exe+"'); "
           "$r.saved=($config.fingerprint -eq '"+fingerprint+"' -and "
           "$config.orca -eq (Get-Command orca.exe).Source); "
           "$r.ok=$r.verified -and $r.saved }; "
           "Write-Output ('OrcaMeshResult '+($r|ConvertTo-Json -Compress))")
    h = mesh.cli("terminal","create","--worktree",node["workspace"],"--title","Orca Mesh verify copy",
                 "--command",cmd,"--shell","powershell.exe",host=node["host"])["terminal"]["handle"]
    try:
        return read_summary(node,h)
    finally:
        mesh.cli("terminal","close","--terminal",h,host=node["host"])

def deploy(name, root, action):
    mesh.require(action in ("inspect","install","login","check","compile","start","upgrade"),"action")
    conf=config.read(mesh.CONFIG)
    validate_target(conf, name)
    ip, online, saved=mesh.discover()
    node=verified_node(conf,name,ip,online,saved)
    mesh.require(node["system"] in ("win32", "darwin"), "Unsupported desktop platform.")
    if action in ("upgrade", "compile"):
        mesh.require(node["system"] == "darwin", "macOS only")
    if action in ("start", "login"):
        mesh.require(node["system"] == "win32", "Windows only")
    def tabs():
        rows=mesh.cli("terminal","list","--worktree",node["workspace"],host=node["host"])["terminals"]
        return {t["tabId"] for t in rows}
    before=tabs()
    if action=="start":
        launch(node,root)
        mesh.require(before.issubset(tabs()),"Review open sessions")
        return deploy(name,root,"check")
    with mesh.Relay(ip) as relay:
        cmd, inbox=template(node,root,relay,action,conf)
        shell=["--shell","powershell.exe"] if node["system"]=="win32" else []
        app=mesh.cli("terminal","create","--worktree",node["workspace"],"--command",cmd,
                      "--title","Orca Mesh desktop "+action,*shell,host=node["host"])
        h=app["terminal"]["handle"]
        try:
            if shell and action=="install":
                time.sleep(10)
                report=verify_copy(node,root)
            else:
                report=read_summary(node,h) if shell else json.loads(inbox.get(timeout=190))
        finally:
            mesh.cli("terminal","close","--terminal",h,host=node["host"])
    after=tabs()
    report["tabClosed"]=app["terminal"]["tabId"] not in after
    report["sessionPreserved"]=before.issubset(after)
    print(name,action,report,flush=True)
    if not report["tabClosed"] or not report["sessionPreserved"] or not report.get("ok"):
        raise mesh.MeshError("Review the workstation before any further changes")
    return report

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", help="Path to mesh.conf")
    parser.add_argument("--staging", help="Override the private package directory")
    parser.add_argument("action", choices=("inspect","install","login","check","compile","start","upgrade"))
    parser.add_argument("name", help="One approved remote registrar")
    args=parser.parse_args()
    cfg=mesh.configure(args.config)
    validate_target(cfg,args.name)
    with mesh.exclusive():
        deploy(args.name,staging_path(cfg,args.staging),args.action)


if __name__=="__main__":
    try:
        main()
    except (mesh.MeshError, OSError, ValueError, KeyError) as exc:
        sys.exit(str(exc) if isinstance(exc,mesh.MeshError) else type(exc).__name__)

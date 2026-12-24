"""User-owned macOS menubar app. Uses the ordinary macOS Login Items API."""
import hashlib
import json
import os
from pathlib import Path
import plistlib
import pwd
import shutil
import subprocess
import tempfile
import time
import urllib.request
import urllib.parse
import ipaddress

home = Path.home()
settings = home / "Library/Application Support/OrcaMesh"
app = home / "Applications/Orca Mesh.app"
script = settings / "desktop.conf"
if not script.exists() and (settings / "desktop.json").is_file():
    script = settings / "desktop.json"
exe = app / "Contents/MacOS/OrcaMesh"
web = urllib.request.build_opener(urllib.request.ProxyHandler({}))
mode = "__ACTION__"
report = dict(ok=False, phase="preflight")
orca = os.getenv("ORCA_CLI_COMMAND") or shutil.which("orca")


def run(*args, timeout=25):
    p = subprocess.run(args, capture_output=True, timeout=timeout)
    if p.returncode:
        if args[0] == "xcrun":
            report["compileErrors"] = [l.split("error: ", 1)[-1][:150] for l in
                                       p.stderr.decode(errors="replace").splitlines()
                                       if "error: " in l and str(home) not in l][:4]
        raise RuntimeError("Failed command")
    return p.stdout


def need(ok):
    if not ok:
        raise ValueError("precondition")


def cli(*args):
    return json.loads(run(orca, *args, "--json"))["result"]


def sha(v):
    return hashlib.sha256(v.encode()).hexdigest()


def build(folder):
    target = folder / "Orca Mesh.app"
    entry = target / "Contents/MacOS/OrcaMesh"
    entry.parent.mkdir(parents=True)
    endpoint = urllib.parse.urlsplit(cfg["controller"])
    need(ipaddress.ip_address(endpoint.hostname) in ipaddress.ip_network("100.64.0.0/10"))
    info = dict(CFBundleName="Orca Mesh", CFBundleDisplayName="Orca Mesh",
                CFBundleIdentifier="dev.local.orcamesh.desktop", CFBundleExecutable="OrcaMesh",
                CFBundlePackageType="APPL", CFBundleShortVersionString="1.1",
                CFBundleVersion="2", LSUIElement=True, LSMinimumSystemVersion="13.0",
                NSLocalNetworkUsageDescription="Report changes to your Orca registrations to the controller over Tailscale.",
                NSAppTransportSecurity={"NSExceptionDomains": {
                    endpoint.hostname: {"NSExceptionAllowsInsecureHTTPLoads": True}}})
    (target / "Contents/Info.plist").write_bytes(plistlib.dumps(info))
    body = web.open("__BINARY__", timeout=15).read()
    need(hashlib.sha256(body).hexdigest() == "__DIGEST__")
    source = folder / "OrcaMesh.m"
    source.write_bytes(body)
    report["phase"] = "compile"
    run("xcrun","clang","-fobjc-arc","-mmacosx-version-min=13.0","-framework","Cocoa",
        "-framework","ServiceManagement",str(source),"-o",str(entry),timeout=125)
    report["phase"] = "verify build"
    run("codesign","--sign","-",str(target))
    run("codesign","--verify","--strict",str(target))
    run(str(entry),"--check")
    report["build"] = True
    return target


def upgrade(built,tmp):
    # Only for an explicitly requested upgrade of the companion menu bar app.
    # Never touch the Orca editor, its data, or other running applications.
    need(app.parent == home / "Applications" and not app.is_symlink())
    info = plistlib.loads((app/"Contents/Info.plist").read_bytes())
    need(info["CFBundleIdentifier"]=="dev.local.orcamesh.desktop" and info["CFBundleVersion"]=="1")
    need(json.loads(script.read_text())["fingerprint"]==cfg["fingerprint"])
    run("codesign","--verify","--strict",str(app))
    report["phase"]="backup"
    backup=settings/"OrcaMesh-1.0.zip"
    need(not backup.exists())
    run("ditto","-c","-k","--keepParent",str(app),str(backup))
    check=tmp/"backup-check"
    run("ditto","-x","-k",str(backup),str(check))
    run("codesign","--verify","--strict",str(check/app.name))
    need(exe.read_bytes()==(check/app.name/"Contents/MacOS/OrcaMesh").read_bytes())
    report["backup"]=True
    helper=tmp/"quit.m"
    helper.write_text('''#import <Cocoa/Cocoa.h>
    int main(int argc, const char **argv) {
      @autoreleasepool {
        if(argc!=2)return 1;
        NSArray *apps=[NSRunningApplication runningApplicationsWithBundleIdentifier:@"dev.local.orcamesh.desktop"];
        if(apps.count!=1)return 2;
        NSRunningApplication *app=apps[0];
        if(![app.bundleURL.path isEqual:[NSString stringWithUTF8String:argv[1]]])return 3;
        return [app terminate]?0:4;
      }
    }''')
    run("xcrun","clang","-fobjc-arc","-framework","Cocoa",str(helper),"-o",str(tmp/"quit"))
    report["phase"]="normal quit"
    run(str(tmp/"quit"),str(app))
    for _ in range(30):
        if subprocess.run(["pgrep","-u",str(os.getuid()),"-x","OrcaMesh"],capture_output=True).returncode==1:
            break
        time.sleep(0.5)
    else:
        raise RuntimeError("still running")
    report["phase"]="replace"
    app.rename(tmp/"previous.app")
    try:
        shutil.copytree(built,app)
        run("codesign","--verify","--strict",str(app))
        need(exe.read_bytes()==(built/"Contents/MacOS/OrcaMesh").read_bytes())
    except Exception:
        if app.exists():
            app.rename(tmp/"failed.app")
        (tmp/"previous.app").rename(app)
        run("open","-g",str(app))
        raise
    report["replacement"]=True


try:
    cfg = json.load(web.open("__CONFIG_URL__", timeout=15))
    need(os.getuid() == os.stat("/dev/console").st_uid and pwd.getpwuid(os.getuid()).pw_dir == str(home))
    need(sha(cli("worktree","ps","--limit","1")["installationId"]) == "__ORIGIN__")
    need(cli("status")["runtime"]["reachable"])
    rows = cli("environment","list")["environments"]
    ids = sorted(sha(r["installationId"]) for r in rows)
    report.update(pinned=True, count=len(rows), folder=settings.exists(), installed=app.exists())
    if mode in ("inspect","compile","install","upgrade"):
        if mode in ("inspect","install"):
            need(not settings.exists() and not app.exists() and not Path("/Applications/Orca Mesh.app").exists())
        need(ids == sorted(cfg["baseline"]))
        report["baseline"] = True
    if mode in ("compile","install","upgrade"):
        with tempfile.TemporaryDirectory(prefix="OrcaMesh-") as tmp:
            built = build(Path(tmp))
            if mode == "install":
                report["phase"] = "copy"
                cfg["orca"] = orca
                settings.mkdir(mode=0o700)
                script.write_text(json.dumps(cfg), encoding="utf-8")
                shutil.copytree(built, app)
                run("codesign","--verify","--strict",str(app))
                need(hashlib.sha256(exe.read_bytes()).digest() ==
                     hashlib.sha256((built / "Contents/MacOS/OrcaMesh").read_bytes()).digest())
            if mode == "upgrade":
                upgrade(built,Path(tmp))
            if mode in ("install","upgrade"):
                report["phase"] = "start"
                started=time.time()
                run("open","-g",str(app),"--args","--first-launch")
                for _ in range(30):
                    if (settings/"status.json").exists() and (settings/"status.json").stat().st_mtime >= started:
                        break
                    time.sleep(1)
    if mode in ("install","upgrade","check"):
        report["phase"]="verify"
        run("codesign","--verify","--strict",str(app))
        report["saved"] = json.loads(script.read_text())["fingerprint"] == cfg["fingerprint"]
        report["running"] = len(run("pgrep","-u",str(os.getuid()),"-x","OrcaMesh").splitlines())
        status = json.loads((settings/"status.json").read_text())
        report["details"]=status
        report["startup"] = status["startup"]
        report["connected"] = status["status"].startswith("Connected to ")
        report["preserved"] = len(cli("environment","list")["environments"]) == len(rows)
        need(report["saved"] and report["running"] == 1 and report["preserved"] and report["startup"])
    report.update(ok=True,phase="done")
except Exception as exc:
    report["error"] = type(exc).__name__
web.open("__TARGET__",json.dumps(report).encode(),timeout=15).read()

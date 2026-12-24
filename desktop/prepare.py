"""Build private, per-user desktop packages. This command never installs them."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import mesh
import mesh_config as settings
from enrollment import digest


def staging_path(cfg, arg):
    if arg:
        return settings.expand(arg)
    value = settings.path_setting(cfg, "staging", mesh.CONFIG)
    return Path(value) if value else mesh.CONFIG.parent / "packages"


def compile_windows(staging):
    mesh.require(os.name == "nt", "The Windows tray app requires a Windows build host.")
    csc = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    mesh.require(csc.is_file(), "Install the .NET Framework 4.x C# compiler.")
    exe = staging / "OrcaMesh.exe"
    mesh.require(not exe.exists(), "Use a fresh staging directory.")
    staging.mkdir(mode=0o700, parents=True, exist_ok=True)
    subprocess.run([str(csc), "/nologo", "/target:winexe", "/optimize+", "/codepage:65001",
                    "/reference:System.Web.Extensions.dll", "/reference:System.Windows.Forms.dll",
                    "/reference:System.Drawing.dll", "/out:" + str(exe), str(HERE / "OrcaMesh.cs")],
                   check=True, timeout=120)
    subprocess.run([str(exe), "--check"], check=True, timeout=20)


def packages(staging, roster):
    settings.validate(roster, ready=True)
    local = roster["self"]
    names = [local, *roster.get("registrars", [])]
    root = staging / "build"
    mesh.require(not root.exists(), "Package directory exists. Use a fresh staging directory.")
    mesh.require((staging / "OrcaMesh.exe").is_file(), "Build the Windows app first with --compile.")
    ip, online, saved = mesh.discover()
    expected = {v["installation"] for k, v in roster["members"].items() if k != local}
    mesh.require(len(saved) == len(expected) and
                 {r.get("installationId") for r in saved} == expected,
                 "Review saved servers and the local roster before enabling enrollment.")
    nodes = mesh.inventory(roster, [], ip, online, saved)
    mesh.require(nodes[local]["system"] == "win32", "The desktop controller runs on Windows.")
    mesh.require(all(nodes[n]["system"] in ("win32", "darwin") for n in names),
                 "The desktop apps require Windows or macOS.")
    pythonw = settings.path_setting(roster, "pythonw", mesh.CONFIG,
                                    str(Path(sys.executable).with_name("pythonw.exe")))
    mesh.require(Path(pythonw).is_file(), "Set paths.pythonw to the windowed Python executable.")
    sources = {k: dict(ip=nodes[k]["ip"], fingerprint=digest(nodes[k]["installation"]))
               for k in names if k != local}
    root.mkdir(mode=0o700)
    for name in names:
        node = nodes[name]
        cfg = dict(name=name, controller=f"http://{ip}:{roster.get('report_port', 47833)}/v1/seen",
                   fingerprint=digest(node["installation"]))
        folder = root / name
        folder.mkdir(mode=0o700)
        if name == local:
            cfg.update(orca=mesh.ORCA, python=pythonw, sources=sources, config_file=str(mesh.CONFIG))
            for filename in ("mesh.py", "mesh_config.py", "peer.py", "peer.ps1"):
                shutil.copyfile(HERE.parent / filename, folder / filename)
            for filename in ("controller.py", "enrollment.py", "registrar.py", "registrar.ps1"):
                shutil.copyfile(HERE / filename, folder / filename)
        if node["system"] == "win32":
            shutil.copyfile(staging / "OrcaMesh.exe", folder / "OrcaMesh.exe")
        else:
            shutil.copyfile(HERE / "OrcaMesh.m", folder / "OrcaMesh.m")
        settings.write(folder / "desktop.conf", cfg, create_only=True)
    print(f"Prepared {len(names)} private desktop packages.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("staging", nargs="?", help="Private directory outside Git")
    parser.add_argument("--config", help="Path to mesh.conf")
    parser.add_argument("--compile", action="store_true", help="Build OrcaMesh.exe with the .NET compiler")
    args = parser.parse_args()
    cfg = mesh.configure(args.config)
    settings.validate(cfg, ready=True)
    staging = staging_path(cfg, args.staging)
    mesh.require(HERE.parent not in [staging, *staging.parents],
                 "Store private packages outside the checkout.")
    if args.compile:
        compile_windows(staging)
    with mesh.exclusive():
        packages(staging, cfg)


if __name__ == "__main__":
    try:
        main()
    except (mesh.MeshError, OSError, KeyError, ValueError, subprocess.SubprocessError) as exc:
        sys.exit(str(exc) if isinstance(exc, mesh.MeshError) else type(exc).__name__)

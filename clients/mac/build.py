"""Build a new user-owned app from a local MeshCore and the menu source.
No bundle is replaced or launched. Run from a private build directory.
"""
import os
import plistlib
import shutil
import subprocess
from pathlib import Path


def run(*args):
    subprocess.run(list(map(str, args)), check=True)


def build(folder: Path, source: Path):
    folder = folder.resolve(strict=True)
    app = folder / "Orca Mesh.app"
    app.mkdir()
    main = app / "Contents/MacOS/OrcaMesh"
    main.parent.mkdir(parents=True)
    core = main.with_name("MeshCore")
    shutil.copyfile(folder / "MeshCore", core)
    os.chmod(core, 0o755)
    info = dict(
        CFBundleName="Orca Mesh", CFBundleDisplayName="Orca Mesh",
        CFBundleIdentifier="dev.local.orcamesh.desktop",
        CFBundleExecutable="OrcaMesh", CFBundlePackageType="APPL",
        CFBundleShortVersionString="2.0", CFBundleVersion="4",
        LSUIElement=True, LSMinimumSystemVersion="13.0",
        NSLocalNetworkUsageDescription="Sync signed Orca Mesh membership with approved Tailscale peers.",
    )
    (app / "Contents/Info.plist").write_bytes(plistlib.dumps(info))
    run("xcrun", "clang", "-fobjc-arc", "-mmacosx-version-min=13.0",
        "-framework", "Cocoa", "-framework", "ServiceManagement", source, "-o", main)
    run("codesign", "--force", "--sign", "-", core)
    run("codesign", "--sign", "-", app)
    run("codesign", "--verify", "--deep", "--strict", app)
    run(main, "--check")
    return app


if __name__ == "__main__":
    build(Path.cwd(), Path(__file__).resolve().with_name("OrcaMesh.m"))

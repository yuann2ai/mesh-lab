"""Offline configuration, privacy and package checks with fictitious hosts."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import mesh
import mesh_config as settings

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE / "desktop"))
import controller
import deliver
import prepare


def sample(names):
    cfg = settings.new("hub")
    cfg["registrars"] = [names[1]]
    cfg["report_port"] = 39001
    for i, name in enumerate(names):
        cfg["members"][name] = {"installation": f"test-install-{i}", "tailnet_id": f"test-node-{i}"}
    return cfg


def hash_of(cfg, name):
    return hashlib.sha256(cfg["members"][name]["installation"].encode()).hexdigest()


class ConfigTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # Windows may expose a short (8.3) temporary directory through TEMP.
        self.root = Path(tmp.name).resolve()
        self.path = self.root / "private settings" / "mesh.conf"
        self.cfg = sample(["hub", "desk", "laptop"])
        for key in ("CONFIG", "ORCA", "TAILSCALE"):
            p = patch.object(mesh, key, getattr(mesh, key))
            p.start()
            self.addCleanup(p.stop)

    def test_example_is_synthetic(self):
        cfg = settings.validate(settings.read(BASE / "mesh.conf.example"))
        self.assertFalse(cfg["members"])
        self.assertFalse(any(cfg["paths"].values()))
        self.assertNotIn(cfg["self"], cfg["registrars"])

    def test_cli_flag_over_env_and_relative_paths(self):
        self.cfg["paths"].update(orca="tools/cli", tailscale="tools/client", staging="packages")
        settings.write(self.path, self.cfg)
        other = self.root / "other.conf"
        settings.write(other, settings.new("other"))
        with patch.dict(os.environ, {"ORCA_MESH_CONFIG": str(other)}):
            self.assertEqual(mesh.configure()["self"], "other")
            cfg = mesh.configure(self.path)
            self.assertEqual(cfg["self"], "hub")
            self.assertEqual(mesh.ORCA, str(self.path.parent / "tools" / "cli"))
            self.assertEqual(mesh.TAILSCALE, str(self.path.parent / "tools" / "client"))
            self.assertEqual(prepare.staging_path(cfg, None), self.path.parent / "packages")

    def test_invalid_settings_fail_closed(self):
        for changed in [dict(registrars=["hub"]), dict(registrars=["missing"]),
                        dict(registrars=["desk","desk"]), dict(report_port=True),
                        dict(report_port=65536), dict(report_port=0), dict(paths={"bad":"abc"}),
                        dict(paths={"orca":"https://invalid.invalid"}), dict(self="../node"),
                        dict(unknown=True)]:
            with self.subTest(changed=changed), self.assertRaises(mesh.MeshError):
                settings.validate(dict(self.cfg, **changed), ready=True)
        self.cfg["members"]["desk"] = self.cfg["members"]["hub"]
        with self.assertRaises(mesh.MeshError):
            settings.validate(self.cfg)

    def test_duplicate_json_key_and_protected_example(self):
        f = self.root / "bad.conf"
        f.write_text('{"self":"a","self":"b"}', encoding="utf-8")
        with self.assertRaises(mesh.MeshError):
            settings.read(f)
        with self.assertRaises(mesh.MeshError):
            settings.location(BASE / "mesh.conf.example")

    def test_migration_never_overwrites_or_imports_extra_fields(self):
        before = self.root / "old.json"
        app = self.root / "app.json"
        settings.write(before, dict(self="hub", members=self.cfg["members"], ignore="private-note"))
        settings.write(app, dict(name="hub", controller="http://100.64.0.1:39001/v1/seen",
                                 fingerprint=hash_of(self.cfg,"hub"),
                                 sources={"desk": {"fingerprint": hash_of(self.cfg,"desk")}},
                                 orca="tools/app", python="tools/window", extra="private-note"))
        old = before.read_bytes(), app.read_bytes()
        updated = settings.import_legacy(before, app)
        self.assertEqual(updated["members"], self.cfg["members"])
        self.assertEqual(updated["registrars"], ["desk"])
        self.assertEqual(updated["report_port"], 39001)
        self.assertNotIn("private-note", json.dumps(updated))
        settings.write(self.path, updated, create_only=True)
        with self.assertRaises(mesh.MeshError):
            settings.write(self.path, {}, create_only=True)
        self.assertEqual(settings.read(self.path), updated)
        self.assertEqual(old, (before.read_bytes(), app.read_bytes()))
        payload = settings.read(app)
        payload["fingerprint"] = "incorrect"
        settings.write(app, payload)
        with self.assertRaises(mesh.MeshError):
            settings.import_legacy(before, app)

    def test_config_check_never_touches_the_network_or_prints_ids(self):
        settings.write(self.path, self.cfg)
        out = io.StringIO()
        with patch.object(mesh, "discover") as network, \
                patch.object(sys, "argv", ["mesh.py","--check-config","--config",str(self.path)]), \
                contextlib.redirect_stdout(out):
            self.assertEqual(mesh.main(), 0)
            network.assert_not_called()
        self.assertNotIn("test-install-", out.getvalue())
        self.assertNotIn(str(self.path), out.getvalue())

    def test_membership_change_does_not_grant_registration_rights(self):
        mesh.CONFIG = self.path
        mesh.save(self.cfg)
        current = mesh.configure(self.path)
        current["members"]["extra"] = {"installation": "other-test", "tailnet_id": "other-node"}
        mesh.save(current)
        after = settings.read(self.path)
        self.assertEqual(after["registrars"], ["desk"])
        self.assertEqual(after["paths"], self.cfg["paths"])
        deliver.validate_target(after, "desk")
        for n in ("extra", "laptop", "hub", "unknown"):
            with self.assertRaises(mesh.MeshError):
                deliver.validate_target(after, n)

    def test_desktop_config_mismatch_is_refused(self):
        opts = dict(name="hub",fingerprint=hash_of(self.cfg,"hub"),
                    controller="http://100.64.0.1:39001/v1/seen",
                    sources={"desk":dict(ip="100.64.0.2",fingerprint=hash_of(self.cfg,"desk"))})
        app = controller.Controller(opts)
        app.check_config(self.cfg)
        for changed in (dict(registrars=[]),dict(report_port=45678)):
            with self.assertRaises(mesh.MeshError):
                app.check_config(dict(self.cfg, **changed))

    def test_private_builds_for_different_cluster_sizes(self):
        with patch.object(mesh,"ORCA","test-cli"):
            for count in (2,4,9):
                names = ["hub"]+[f"station{i}" for i in range(1,count)]
                cfg = sample(names)
                cfg["paths"]["pythonw"] = sys.executable
                cfg["registrars"] = names[1::2]
                mesh.CONFIG = self.path
                folder = self.root / str(count)
                folder.mkdir()
                (folder/"OrcaMesh.exe").write_bytes(b"test only")
                saved = [dict(installationId=cfg["members"][n]["installation"]) for n in names[1:]]
                nodes = {name: dict(ip=f"100.64.0.{i+1}",system="win32",**cfg["members"][name])
                         for i,name in enumerate(names)}
                with patch.object(mesh,"discover",return_value=("100.64.0.1",{},saved)), \
                        patch.object(mesh,"inventory",return_value=nodes), \
                        contextlib.redirect_stdout(io.StringIO()):
                    prepare.packages(folder,cfg)
                built = folder / "build"
                self.assertEqual({p.name for p in built.iterdir()}, {"hub",*cfg["registrars"]})
                core = settings.read(built/"hub"/"desktop.conf")
                self.assertEqual(set(core["sources"]),set(cfg["registrars"]))
                self.assertEqual(core["controller"],"http://100.64.0.1:39001/v1/seen")
                for name in cfg["registrars"]:
                    observer = settings.read(built / name / "desktop.conf")
                    self.assertEqual(set(observer), {"name","controller","fingerprint"})
                    self.assertNotIn("test-install-", json.dumps(observer))

    def test_installer_keeps_local_settings_out_of_terminal_history(self):
        folder = self.root / "build"
        cfg = self.cfg
        token = hash_of(cfg, "desk")
        endpoint = "http://100.64.0.1:39001/v1/seen"
        settings.write(folder/"hub"/"desktop.conf",
                       dict(name="hub", fingerprint=hash_of(cfg,"hub"), controller=endpoint,
                            sources={"desk": {}}, config_file="private-location"))
        settings.write(folder/"desk"/"desktop.conf",
                       dict(name="desk", fingerprint=token, controller=endpoint))
        (folder/"desk"/"OrcaMesh.exe").write_bytes(b"fake executable")
        node = dict(name="desk", system="win32", ip="127.0.0.1", **cfg["members"]["desk"])
        with mesh.Relay(node["ip"]) as relay:
            body, inbox = deliver.template(node, self.root, relay, "inspect", cfg)
            self.assertIsNone(inbox)
            for value in (endpoint, hash_of(cfg,"laptop"), "private-location", "__CONFIG_URL__"):
                self.assertNotIn(value, body)
            data = next(json.loads(v[1]) for v in relay.routes.values()
                        if v[1] and v[1].startswith(b"{"))
            self.assertEqual(set(data["baseline"]), {hash_of(cfg,n) for n in ("hub","laptop")})
            if shutil.which("powershell.exe"):
                parser = ("$t=[Console]::In.ReadToEnd();$e=$null;"
                          "[void][Management.Automation.Language.Parser]::ParseInput("
                          "$t,[ref]$null,[ref]$e);exit $e.Count")
                subprocess.run(["powershell.exe","-NoProfile","-Command",parser],
                               input=body.encode(),capture_output=True,timeout=20,check=True)

    def test_legacy_controller_falls_back_without_overwriting(self):
        old = self.root / "members.json"
        legacy = {k:self.cfg[k] for k in ("self","members")}
        settings.write(old, legacy)
        original = old.read_bytes()
        with patch.object(settings,"default_dir",return_value=self.root), \
                patch.dict(os.environ,{"ORCA_MESH_CONFIG":""}):
            self.assertEqual(mesh.configure(legacy=True), legacy)
            self.assertEqual(mesh.CONFIG, old)
            modern = self.root / "mesh.conf"
            settings.write(modern, self.cfg)
            self.assertEqual(mesh.configure(legacy=True), self.cfg)
            self.assertEqual(mesh.CONFIG, modern)
        self.assertEqual(old.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()

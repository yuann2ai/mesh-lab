"""Offline checks. No access to real Orca, its credentials or the tailnet."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request

import mesh
import peer


class MeshTests(unittest.TestCase):
    def setUp(self):
        self.nodes = {
            f"pc{i}": dict(host=f"id{i}" if i else None, installation=f"install{i}",
                           runtime=f"run{i}", ip=f"100.64.0.{i+1}")
            for i in range(8)
        }

    def test_join_and_repeat(self):
        # The controller has already registered the new server.
        links = {(a, b) for a in self.nodes for b in self.nodes if a != b and
                 ((a != "pc7" and b != "pc7") or a == "pc0")}
        self.assertEqual(len(links), 43)

        def fake_remote(relay, node, action, **kwargs):
            name = next(k for k, v in self.nodes.items() if v == node)
            self.assertEqual(action, "scan")
            return {"rows": [dict(name=b, installation=self.nodes[b]["installation"],
                                  runtime=self.nodes[b]["runtime"], ok=True, urls=[])
                             for a, b in links if a == name]}

        def fake_connect(relay, nodes, src, target):
            self.assertNotIn((src, target), links)
            links.add((src, target))

        def status(*args, host):
            return {"runtime": dict(reachable=True, connectionState="connected",
                                    runtimeId=host.replace("id", "run"))}

        with patch.object(mesh, "remote", fake_remote), patch.object(mesh, "cli", status), \
                patch.object(mesh, "connect", side_effect=fake_connect) as add, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(mesh.reconcile(None, self.nodes, False))
            add.assert_not_called()
            self.assertTrue(mesh.reconcile(None, self.nodes, True))
            self.assertEqual(len(links), 56)
            self.assertEqual(add.call_count, 13)
            self.assertTrue(mesh.reconcile(None, self.nodes, True))
            self.assertEqual(add.call_count, 13)

    def test_alias_and_conflicts(self):
        target = self.nodes["pc1"]
        row = dict(name="OTHER", installation="install1", runtime="run1", ok=True, urls=[])
        check = lambda: mesh.classify([row], "pc1", target)
        self.assertEqual(check(), "ok")
        row.update(name="PC1", installation="unknown")
        self.assertEqual(check(), "conflict")
        row.update(installation="install1", ok=False)
        self.assertEqual(check(), "offline")
        row.update(ok=True, runtime="wrong")
        self.assertEqual(check(), "conflict")

    def test_conflict_blocks_add(self):
        with patch.object(mesh, "scan", return_value={("a", "b"): "missing",
                                                      ("b", "a"): "conflict"}), \
                patch.object(mesh, "connect") as add:
            with self.assertRaises(mesh.MeshError):
                mesh.reconcile(None, self.nodes, True)
            add.assert_not_called()

    def test_bad_names_and_ips(self):
        for bad in ["local", "--help", "a b", "x;echo", ""]:
            with self.assertRaises(mesh.MeshError):
                mesh.valid_name(bad)
        with self.assertRaises(mesh.MeshError):
            mesh.endpoint(dict(name="bad", endpoints=[dict(id="1", endpoint="ws://127.0.0.1")]))

    def test_single_use(self):
        web = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with mesh.Relay("127.0.0.1") as relay:
            for source in ("127.0.0.2", "127.0.0.1"):
                url, _ = relay.route(source, b"test")
                if source == "127.0.0.1":
                    self.assertEqual(web.open(url).read(), b"test")
                with self.assertRaises(urllib.error.HTTPError) as error:
                    web.open(url)
                self.assertEqual(error.exception.code, 403)

    def test_mac_peer(self):
        def fake(*args):
            if args == ("status",):
                return {"result": {"runtime": {"runtimeId": "run1"}}}
            if args[:2] == ("environment", "list"):
                return {"result": {"environments": []}}
            if args[0] == "pair":
                return {"result": {"pairingUrl": "orca://pair?fake"}}
            self.assertEqual(args, ("environment", "add", "--name", "pc0",
                                    "--pairing-code", "orca://pair?fake"))
            return {"ok": True}
        with patch.object(peer, "run", fake), mesh.Relay("127.0.0.1") as relay:
            web = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            params = dict(runtime="run1", ip="127.0.0.1", name="pc0", target="install0")
            code = peer.perform(dict(params, action="issue"), web)["code"]
            link, _ = relay.route("127.0.0.1", code.encode())
            self.assertTrue(peer.perform(dict(params, action="add", link=link), web)["added"])

    @unittest.skipUnless(shutil.which("powershell.exe"), "Windows PowerShell only")
    def test_windows_peer(self):
        stub = """
switch ($args[0]) {
    'status' { '{"result":{"runtime":{"runtimeId":"run1"}}}' }
    'pair' { '{"result":{"pairingUrl":"orca://pair?fake"}}' }
    'environment' {
        if ($args[1] -eq 'list') { '{"ok":true,"result":{"environments":[]}}' }
        elseif ($args[5] -eq 'orca://pair?fake') { '{"ok":true}' }
        else { '{"ok":false}' }
    }
}
exit 0
"""
        with tempfile.TemporaryDirectory() as tmp, mesh.Relay("127.0.0.1") as relay:
            mock = Path(tmp) / "fake.ps1"
            mock.write_text(stub)
            env = dict(os.environ, ORCA_CLI_COMMAND=str(mock))

            def perform(action, **opts):
                p = dict(runtime="run1", action=action, ip="127.0.0.1", **opts)
                request, _ = relay.route(p["ip"], json.dumps(p).encode())
                response, inbox = relay.route(p["ip"])
                cmd = mesh.command("win32", request, response)
                self.assertNotIn("orca://pair", cmd)
                subprocess.run(cmd.split(), env=env, timeout=20, capture_output=True, check=True)
                return json.loads(inbox.get(timeout=2))

            code = perform("issue")["code"]
            url, _ = relay.route("127.0.0.1", code.encode())
            self.assertTrue(perform("add", name="pc0", target="install0", link=url)["added"])

    def test_single_controller_lock(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(mesh, "CONFIG", Path(tmp) / "m.json"):
            with mesh.exclusive():
                with self.assertRaises(mesh.MeshError):
                    with mesh.exclusive():
                        self.fail("concurrent launch")
            with mesh.exclusive():
                pass

"""No real sessions, startup items or pairings in these tests."""
import copy
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest import mock
import uuid
from urllib.request import build_opener, ProxyHandler, Request
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parent))
import controller as c
import enrollment as e
import mesh


def fixture(i):
    ip = f"100.64.0.{i+1}"
    return {"id":str(uuid.uuid4()), "name": "pc"+str(i), "installationId": str(uuid.uuid4()),
            "hostPlatform":"win32", "runtimeId":str(uuid.uuid4()),
            "endpoints":[{"id":"1","endpoint":f"ws://{ip}:6768"}], "preferredEndpointId":"1"}


class DesktopTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        for module, key, name in [(mesh,"CONFIG","members"),(c,"STATE","pending"),(c,"DISPLAY","status")]:
            p = mock.patch.object(module,key,root / (name+".json"))
            p.start()
            self.addCleanup(p.stop)
        self.rows = [fixture(i) for i in range(9)]
        self.fp = [e.digest(row["installationId"]) for row in self.rows]
        self.net = {mesh.endpoint(row):f"device{i}" for i,row in enumerate(self.rows)}
        self.conf = {"self":"pc0", "members":{
            row["name"]:mesh.member(row["name"], mesh.endpoint(row), self.net, row["installationId"])
            for row in self.rows[:7]}}
        mesh.save(self.conf)
        self.opts = {"controller":"http://100.64.0.1:47833/v1/seen",
                     "name":"pc0","fingerprint":self.fp[0],
                     "sources":{f"pc{i}":{"ip":mesh.endpoint(self.rows[i]),"fingerprint":self.fp[i]}
                                for i in range(1,7)}}
        self.agent = c.Controller(self.opts)
        self.agent.listen = lambda: None

    def test_scope(self):
        for i in range(1,7):
            msg = {"origin": self.fp[i], "v":1, "ids":self.fp[:8]}
            reports = c.Reports(self.opts["sources"])
            self.assertTrue(reports.accept(mesh.endpoint(self.rows[i]),msg))
            self.assertEqual(c.find_new(self.conf,self.rows[1:7],reports.snapshot()),{self.fp[7]:f"pc{i}"})
            self.assertFalse(reports.accept(mesh.endpoint(self.rows[7]),msg))
            self.assertFalse(reports.accept("127.0.0.1",msg))
            self.assertFalse(reports.accept(mesh.endpoint(self.rows[i]),dict(msg,ids=["wrong"])))
            self.assertFalse(reports.accept(mesh.endpoint(self.rows[i]),dict(msg,origin=self.fp[8])))
            self.assertEqual(c.find_new(self.conf,self.rows[1:8],reports.snapshot()),{self.fp[7]:"pc0"})

    def test_expiration(self):
        with mock.patch.object(c.time,"monotonic",return_value=100):
            self.agent.reports.accept("100.64.0.2",dict(v=1,origin=self.fp[1],ids=self.fp[:7]))
        with mock.patch.object(c.time,"monotonic",return_value=210):
            self.assertEqual(self.agent.reports.snapshot(),{})

    def test_notification_cannot_pair_a_pc(self):
        with mock.patch.object(e,"verified_node",return_value={"ip":"100.64.0.2"}), \
             mock.patch.object(e,"relay_rows",return_value=self.rows[:7]), \
             mock.patch.object(mesh,"Relay"), mock.patch.object(e,"forward") as forward:
            with self.assertRaises(ValueError):
                self.agent.candidate(self.fp[7],"pc1",self.conf,"100.64.0.1",self.net,self.rows[1:7])
            forward.assert_not_called()

    def test_gate(self):
        allowed = self.rows[7]
        members = self.conf["members"]
        for patch in [dict(name="PC0"),dict(installationId=self.rows[5]["installationId"]),
                      dict(name="--bad"),dict(installationId="unknown"),dict(hostPlatform="android"),
                      dict(endpoints=self.rows[0]["endpoints"])]:
            with self.assertRaises(mesh.MeshError):
                e.validate_candidate(dict(allowed,**patch),members,self.net,self.rows[1:7],True)
        self.assertEqual(e.validate_candidate(allowed,members,self.net,self.rows[1:7],True)[0],"pc7")

    def test_event_join_offline_resume(self):
        original = self.rows[1:7]
        saved = original.copy()
        online = self.net.copy()
        offline = online.pop("100.64.0.7")
        links = {(f"pc{i}",f"pc{j}") for i in range(7) for j in range(7) if i!=j}
        links.add(("pc2","pc7"))
        added = []
        def calls(*a):
            if a[:2] == ("environment","add"):
                self.assertEqual(a[3],"pc7")
                saved.append(self.rows[7])
                links.add(("pc0","pc7"))
            elif a[:2] == ("environment","list"):
                return dict(environments=saved)
            else:
                raise AssertionError(a[:2])
        def local(config,name,*_):
            return dict(name=name, ip=mesh.endpoint(self.rows[int(name[-1])]), runtime=name)
        def verify(relay,nodes,pending):
            return {(a,b):"ok" if (a,b) in links else "missing" for a,b in pending if a in nodes and b in nodes}
        def insert(relay,nodes,a,b):
            self.assertNotIn((a,b),links)
            self.assertIn("pc7",(a,b))
            links.add((a,b))
            added.append((a,b))

        with mock.patch.object(mesh,"discover",side_effect=lambda:("100.64.0.1",online,saved)), \
             mock.patch.object(mesh,"Relay"),mock.patch.object(mesh,"cli",side_effect=calls), \
             mock.patch.object(e,"verified_node",side_effect=local), \
             mock.patch.object(e,"relay_rows",return_value=self.rows[:8]), \
             mock.patch.object(e,"resolve",side_effect=lambda r,s,row:row), \
             mock.patch.object(e,"forward",return_value="test") as fwd, \
             mock.patch.object(mesh,"connect",side_effect=insert), \
             mock.patch.object(e,"verify_edges",side_effect=verify):
            a = self.agent
            a.tick()
            self.assertEqual(len(links),43)
            self.assertTrue(a.reports.accept("100.64.0.3",dict(v=1,origin=self.fp[2],ids=self.fp[:8])))
            a.tick()
            self.assertEqual(len(links),54)
            self.assertEqual(a.pending,2)
            self.assertEqual(fwd.call_count,1)
            online["100.64.0.7"] = offline
            b = c.Controller(self.opts)
            b.listen = lambda:None
            b.tick()
            self.assertEqual(len(links),56)
            self.assertEqual(b.pending,0)
            self.assertEqual(len(added),12)
            links.remove(("pc3","pc7"))
            b.tick()
            self.assertNotIn(("pc3","pc7"),links)
            self.assertEqual(len(added),12)

    def test_local_join_and_crash_recovery(self):
        cfg = copy.deepcopy(self.conf)
        cfg["members"]["pc7"]=mesh.member("pc7","100.64.0.8",self.net,self.rows[7]["installationId"])
        state = {"pending":[],"completed":0}
        with mock.patch.object(mesh,"save",side_effect=OSError):
            with self.assertRaises(OSError):
                self.agent.persist(self.conf,cfg,"pc7",state)
        recovered=self.agent.restore(c.read_json(mesh.CONFIG))
        self.assertEqual(c.read_json(mesh.CONFIG),cfg)
        self.assertEqual(len(recovered["pending"]),13)
        self.assertNotIn(["pc0","pc7"],recovered["pending"])
        self.assertIn(["pc7","pc0"],recovered["pending"])

    def test_existing_grants_and_pause(self):
        with mock.patch.object(e,"verify_edges",return_value={("a","b"):"conflict"}), \
             mock.patch.object(mesh,"connect") as join:
            with self.assertRaises(mesh.MeshError):
                e.sync(None,{},[["a","b"]],lambda:None,lambda:True)
            join.assert_not_called()
        with mock.patch.object(mesh,"discover") as discover:
            self.agent.signal("pause")
            self.agent.tick()
            discover.assert_not_called()

    def test_http_boundary(self):
        self.opts["sources"]["pc1"]["ip"]="127.0.0.1"
        a = c.Controller(self.opts)
        a.address="127.0.0.1"
        a.port=0
        a.listen()
        self.addCleanup(a.close)
        url="http://127.0.0.1:%d/v1/seen"%a.listener.server_address[1]
        web=build_opener(ProxyHandler({}))
        with self.assertRaises(HTTPError):
            web.open(Request(url,data=b'{}'),timeout=5)
        payload={"origin":self.fp[1],"ids":self.fp[:7],"v":1}
        self.assertEqual(web.open(Request(url,data=json.dumps(payload).encode()),timeout=5).status,200)
        self.assertEqual(set(a.reports.snapshot()),{"pc1"})


if __name__=="__main__":
    unittest.main()

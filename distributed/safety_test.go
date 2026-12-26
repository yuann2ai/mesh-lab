package main

import (
	"bytes"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestRejectUnsignedAndCollision(t *testing.T) {
	x := testLab(t, 2)
	a, b := x.core[0], x.core[2]
	g := x.policy.group()
	consent := sign(b.key, consentPayload(g, b.self))
	alt := b.self
	alt.IP = a.self.IP
	for _, bad := range []Grant{
		approve(a.key, g, b.self, ""),
		approve(b.key, g, b.self, consent),
		approve(a.key, hash([]byte("other")), b.self, consent),
		approve(a.key, g, alt, sign(b.key, consentPayload(g, alt))),
		approve(a.key, g, a.self, ""),
	} {
		if _, _, e := mergeRecords(x.policy, x.roster.Changes, Changes{Grants: []Grant{bad}}); e == nil {
			t.Fatal("accepted invalid grant")
		}
	}
	if _, e := a.receive(Packet{Op: "sync", Group: g, From: b.self, Update: &x.roster.Changes}); e == nil {
		t.Fatal("returned roster")
	}
	if _, e := a.receive(Packet{Op: "offer", Group: g, From: b.self}); e == nil || x.local[0].offers != 0 {
		t.Fatal("issued unapproved offer")
	}
	if _, e := a.receive(Packet{Op: "offer", Group: g, From: x.core[1].self}); e == nil {
		t.Fatal("attempted registrar repair")
	}
	untrusted := testDevice(11, testKey(t))
	untrusted.TailID = "excluded-id"
	if x.policy.admissible(untrusted) {
		t.Fatal("excluded peer accepted")
	}
	a.network.Available[untrusted.IP] = untrusted.TailID
	if a.start(untrusted.IP) == nil {
		t.Fatal("excluded target contacted")
	}
}
func TestPairRefusalAndExpiry(t *testing.T) {
	x := testLab(t, 2)
	a, b := x.core[0], x.core[2]
	a.registrations(nil)
	a.registrations([]Row{savedRow(b.self)})
	a.contact()
	if !b.view().Pending {
		t.Fatal("registration trigger")
	}
	must(t, b.action(Command{Action: "decline", Request: b.view().Request}))
	a.contact()
	if b.joined || a.idx.has(b.self) || a.view().Pending {
		t.Fatal("declined")
	}
	must(t, b.action(Command{Action: "join", IP: a.self.IP}))
	b.contact()
	cmd := Command{Action: "approve", Request: b.view().Request, Code: b.view().Code}
	b.pending.start = time.Now().Add(-11 * time.Minute)
	if b.action(cmd) == nil || b.view().Pending {
		t.Fatal("expired code")
	}
}
func TestSyncBlockAndStaleWrite(t *testing.T) {
	x := testLab(t, 3)
	x.admit(0, 3, true)
	x.round(0, 1, 2, 3)
	a, b, guest := x.core[0], x.core[1], x.core[3]
	stale := guest.book.Changes
	if guest.action(Command{Action: "join", IP: x.core[4].self.IP}) == nil {
		t.Fatal("ordinary member invited")
	}
	if a.action(Command{Action: "block", Key: b.self.Key}) == nil {
		t.Fatal("changed registrar policy")
	}
	must(t, b.action(Command{Action: "block", Key: guest.self.Key}))
	x.round(1, 0, 2)
	for _, i := range []int{0, 1, 2} {
		v := x.core[i]
		_, idx, e := mergeRecords(x.policy, v.book.Changes, stale)
		must(t, e)
		if !idx.blocked(guest.self) || idx.has(guest.self) || v.idx.has(guest.self) {
			t.Fatal("stale resurrection")
		}
	}
	if _, e := a.receive(Packet{Op: "offer", Group: x.policy.group(), From: guest.self}); e == nil {
		t.Fatal("blocked offer")
	}
}
func TestNoSilentRepair(t *testing.T) {
	x := testLab(t, 2)
	x.admit(0, 2, false)
	a, b := x.core[0], x.core[2]
	x.local[0].savedPeers[b.self.Key] = b.self
	x.round(0, 2)
	x.round(2, 0)
	x.directions(t, 0, 2)
	if x.local[0].adds != 0 {
		t.Fatal("touched existing link")
	}
	delete(x.local[0].savedPeers, b.self.Key)
	delete(a.verified, b.self.Key)
	if a.reconcile(b.self) == nil || x.local[0].adds != 0 {
		t.Fatal("restored deleted link")
	}
	restarted, e := newAgent(a.dir, a.cfg, a.key, x.local[0])
	must(t, e)
	must(t, restarted.refresh())
	if !restarted.book.Links[b.self.Key].Checked {
		t.Fatal("lost journal")
	}
	x.local[0].self.Installation = "another"
	if restarted.refresh() == nil || restarted.ready() {
		t.Fatal("changed profile")
	}
}
func TestLateRegistrarCertificate(t *testing.T) {
	x := testLab(t, 2)
	for i := 0; i < 2; i++ {
		a := x.core[i]
		c, e := a.seedProof(a.self)
		must(t, e)
		idx, e := x.policy.index(c)
		must(t, e)
		must(t, a.commit(Book{x.policy, c, map[string]Journal{}}, idx))
	}
	x.online(1, 2)
	x.admit(1, 2, false)
	x.online(0, 2)
	x.round(2, 0)
	x.round(0, 2)
	x.directions(t, 0, 2)
}
func TestPinningAndBadFrames(t *testing.T) {
	x := testLab(t, 2)
	a, b, c := x.core[0], x.core[1], x.core[2]
	if _, e := x.send(a.cert, b.self.IP, b.self.TailID, c.self.Key, Packet{Op: "probe", From: a.self, Group: x.policy.group()}); e == nil {
		t.Fatal("wrong tls key")
	}
	if _, e := x.send(a.cert, b.self.IP, b.self.TailID, b.self.Key, Packet{Op: "probe", From: c.self, Group: x.policy.group()}); e == nil {
		t.Fatal("borrowed identity")
	}
	if _, e := unframe(bytes.NewReader([]byte{0xff, 0xff, 0xff, 0xff}), maxFrame); e == nil {
		t.Fatal("oversize")
	}
	link := demoLink(a.self)
	if !offerFor(link, a.self.IP, a.self.Installation) || offerFor(link, b.self.IP, a.self.Installation) || offerFor(link, a.self.IP, b.self.Installation) || offerFor(link+"&x=1", a.self.IP, a.self.Installation) {
		t.Fatal("offer routing")
	}
	for _, s := range []string{"127.0.0.1", "192.168.1.1", "100.128.1.1", "::1", "test", ""} {
		if ipOK(s) {
			t.Fatal("invalid tail address")
		}
	}
	bad := savedRow(a.self)
	bad.InstallationID = "other"
	if _, e := classify([]Row{bad}, a.self); e != incompatible {
		t.Fatal("conflicting saved server")
	}
	if _, e := classify([]Row{savedRow(a.self), savedRow(a.self)}, a.self); e != incompatible {
		t.Fatal("ambiguous routes")
	}
}
func TestProvisionIdempotent(t *testing.T) {
	x := testLab(t, 2)
	dir := t.TempDir()
	f := filepath.Join(dir, "plan.conf")
	plan := Plan{x.policy.Primary, x.policy.Seeds, x.policy.Deny, []Device{x.core[0].self}}
	must(t, save(f, plan))
	must(t, issue(dir))
	must(t, issue(dir))
	path := filepath.Join(dir, "approved.conf")
	b, e := os.ReadFile(path)
	must(t, e)
	k, e := localKey(filepath.Join(dir, "authority.key"), false)
	must(t, e)
	if strings.Contains(string(b), enc.EncodeToString(k.Seed())) {
		t.Fatal("owner key disclosed")
	}
	plan.Devices = append(plan.Devices, x.core[1].self)
	must(t, save(f, plan))
	must(t, issue(dir))
	plan.Devices = plan.Devices[:1]
	must(t, save(f, plan))
	if issue(dir) == nil {
		t.Fatal("lost registrar")
	}
	plan.Primary = "something-else"
	must(t, save(f, plan))
	if issue(dir) == nil {
		t.Fatal("changed policy")
	}
}

package main

import (
	"bytes"
	"encoding/json"
	"path/filepath"
	"testing"
	"time"
)

func TestSimultaneousRegistration(t *testing.T) {
	x := testLab(t, 2)
	x.online(0, 2)
	a, b := x.core[0], x.core[2]
	for _, v := range []*Agent{a, b} {
		v.registrations(nil)
	}
	a.registrations([]Row{savedRow(b.self)})
	b.registrations([]Row{savedRow(a.self)})
	for i := 0; i < 2; i++ {
		a.contact()
		b.contact()
	}
	first, last := a.view(), b.view()
	if first.Code == "" || first.Code != last.Code || first.Request != last.Request {
		t.Fatal("did not converge on one request")
	}
	for _, v := range []*Agent{a, b} {
		must(t, v.action(Command{Action: "approve", Request: first.Request, Code: first.Code}))
	}
	for i := 0; i < 3; i++ {
		a.contact()
		b.contact()
	}
	x.round(0, 2)
	x.round(2, 0)
	x.directions(t, 0, 2)
	for _, v := range []*Agent{a, b} {
		s := v.view()
		if s.Members != 3 || s.Online != 1 || s.Inbound != 1 || s.Outbound != 1 || s.Pending {
			t.Fatalf("two devices online, wrong tray state %+v", s.Health)
		}
		if bytes.Contains(message(s.Health), []byte(v.self.Key)) || bytes.Contains(message(s.Health), []byte(v.self.IP)) {
			t.Fatal("health discloses device data")
		}
	}
	x.online(0, 1, 2)
	for i := 0; i < 3; i++ {
		x.round(1, 0, 2)
	}
	x.directions(t, 0, 1, 2)
	for _, v := range x.core[:3] {
		s := v.view()
		if s.Online != 2 || s.Inbound != 2 || s.Outbound != 2 || s.Pending {
			t.Fatalf("three devices online, wrong tray state %+v", s.Health)
		}
	}
}
func TestPauseAndWrongEnrollmentAddress(t *testing.T) {
	x := testLab(t, 2)
	a, b := x.core[0], x.core[2]
	must(t, a.action(Command{Action: "pause"}))
	if a.view().State != "paused" || a.action(Command{Action: "join", IP: b.self.IP}) == nil {
		t.Fatal("pause ignored")
	}
	must(t, a.action(Command{Action: "resume"}))
	if a.ready() {
		t.Fatal("resumed with stale network")
	}
	must(t, a.refresh())
	a.registrations(nil)
	row := savedRow(b.self)
	row.InstallationID = "different"
	a.registrations([]Row{row})
	a.contact()
	if a.view().Code != "" || a.idx.has(b.self) {
		t.Fatal("accepted conflicting installation")
	}
	a.refreshed = time.Now().Add(-time.Hour)
	if a.ready() {
		t.Fatal("expired network")
	}
}
func TestLateApprovalAndRejection(t *testing.T) {
	x := testLab(t, 2)
	a, b := x.core[0], x.core[2]
	must(t, a.action(Command{Action: "join", IP: b.self.IP}))
	a.contact()
	v := b.view()
	must(t, b.action(Command{Action: "approve", Request: v.Request, Code: v.Code}))
	a.contact()
	if a.idx.has(b.self) || b.joined {
		t.Fatal("granted access on consent alone")
	}
	must(t, a.action(Command{Action: "decline", Request: v.Request}))
	a.contact()
	if b.view().Pending || a.view().Pending || b.joined {
		t.Fatal("stale approval")
	}
	if a.action(Command{Action: "approve", Request: v.Request, Code: v.Code}) == nil {
		t.Fatal("replayed confirmation")
	}
}
func TestDirectionalRemovalAndOfferLease(t *testing.T) {
	x := testLab(t, 2)
	x.admit(0, 2, false)
	a, b, c := x.core[0], x.core[1], x.core[2]
	b.syncAll()
	req := Packet{Op: "offer", From: a.self, Group: x.policy.group()}
	res, e := c.receive(req)
	must(t, e)
	if !offerFor(res.Link, c.self.IP, c.self.Installation) {
		t.Fatal("wrong server")
	}
	req.From = b.self
	if _, e = c.receive(req); e == nil {
		t.Fatal("two consumers")
	}
	if _, e = c.receive(Packet{Op: "ack", From: a.self, Group: x.policy.group()}); e != nil {
		t.Fatal(e)
	}
	if _, e = c.receive(req); e != nil {
		t.Fatal("lease didn't release")
	}
	req.From = a.self
	if _, e = c.receive(req); e == nil {
		t.Fatal("offer after receipt")
	}
}
func TestIsolatedFirstRunAndPrivateFiles(t *testing.T) {
	x := testLab(t, 1)
	dir := t.TempDir()
	cfg := x.core[0].cfg
	must(t, save(filepath.Join(dir, settingsFile), cfg))
	a, e := initialize(dir, cfg.Name)
	must(t, e)
	again, e := initialize(dir, cfg.Name)
	must(t, e)
	if !bytes.Equal(a.key, again.key) || a.joined {
		t.Fatal("local identity changed")
	}
	if _, e := initialize(dir, "renamed"); e == nil {
		t.Fatal("silent rename")
	}
	raw := message(x.roster)
	var b Book
	must(t, strictly(raw, &b))
	if !json.Valid(raw) || strictly(append(append([]byte{}, raw...), raw...), &b) == nil {
		t.Fatal("accepted extra records")
	}
	must(t, save(filepath.Join(dir, stateFile), x.roster))
	if _, e = openClient(dir); e == nil {
		t.Fatal("copied roster accepted")
	}
	if _, e = localKey(filepath.Join(dir, "absent.key"), false); e == nil {
		t.Fatal("missing identity")
	}
}

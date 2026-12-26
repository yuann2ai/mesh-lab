package main

import (
	"crypto/ed25519"
	"crypto/rand"
	"crypto/tls"
	"encoding/json"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"
)

type stub struct {
	self         Device
	net          Network
	mu           sync.Mutex
	savedPeers   map[string]Device
	offers, adds int
}

func (s *stub) network() (Network, error) { return s.net, nil }
func (s *stub) identity() (string, error) { return s.self.Installation, nil }
func savedRow(d Device) Row {
	var r Row
	raw := message(map[string]any{"id": "row-" + d.Name, "name": d.Name, "installationId": d.Installation, "endpoints": []any{map[string]string{"id": "x", "endpoint": "ws://" + d.IP + ":6768"}}})
	json.Unmarshal(raw, &r)
	return r
}
func (s *stub) saved() ([]Row, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	var rows []Row
	for _, d := range s.savedPeers {
		rows = append(rows, savedRow(d))
	}
	return rows, nil
}
func (s *stub) verify(d Device) error {
	rows, _ := s.saved()
	_, e := classify(rows, d)
	return e
}
func demoLink(d Device) string {
	v := map[string]any{"v": 2, "endpoint": "ws://" + d.IP + ":6768", "deviceToken": "mock", "publicKeyB64": "mock", "scope": "runtime", "hostDescriptor": map[string]string{"installationId": d.Installation}}
	return "orca://pair?code=" + enc.EncodeToString(message(v))
}
func (s *stub) offer(ip string) (string, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if ip != s.self.IP {
		return "", denied
	}
	s.offers++
	return demoLink(s.self), nil
}
func (s *stub) add(d Device, link string) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	if _, ok := s.savedPeers[d.Key]; ok || link != demoLink(d) {
		return denied
	}
	s.savedPeers[d.Key] = d
	s.adds++
	return nil
}

type lab struct {
	t      *testing.T
	core   []*Agent
	local  []*stub
	root   ed25519.PrivateKey
	policy Policy
	roster Book
	count  int
	wg     sync.WaitGroup
}

func must(t *testing.T, e error) {
	t.Helper()
	if e != nil {
		t.Fatal(e)
	}
}
func testKey(t *testing.T) ed25519.PrivateKey {
	_, k, e := ed25519.GenerateKey(rand.Reader)
	must(t, e)
	return k
}
func testDevice(i int, k ed25519.PrivateKey) Device {
	return Device{Pin{fmt.Sprintf("unit-%d", i), fmt.Sprintf("100.64.7.%d", i+1), fmt.Sprintf("app%d", i), fmt.Sprintf("peer%d", i)}, keyOf(k)}
}
func testLab(t *testing.T, n int) *lab {
	t.Helper()
	x := &lab{t: t, root: testKey(t), count: n}
	plan := Plan{Primary: "unit-0", Deny: []string{hash([]byte("excluded-id"))}}
	for i := 0; i < n+2; i++ {
		k := testKey(t)
		d := testDevice(i, k)
		s := &stub{self: d, net: Network{d.IP, d.TailID, map[string]string{}}, savedPeers: map[string]Device{}}
		if i < n {
			plan.Seeds = append(plan.Seeds, d.Pin)
			plan.Devices = append(plan.Devices, d)
		}
		dir := t.TempDir()
		a, e := newAgent(dir, Settings{d.Name, dir, dir, port}, k, s)
		must(t, e)
		a.send = x.send
		x.local = append(x.local, s)
		x.core = append(x.core, a)
	}
	t.Cleanup(x.wg.Wait)
	b, e := certify(x.root, plan)
	must(t, e)
	x.roster = b
	x.policy = b.Policy
	idx, e := b.Policy.index(b.Changes)
	must(t, e)
	for i, a := range x.core {
		must(t, a.refresh())
		if i < n {
			must(t, a.commit(b, idx))
			for j, d := range plan.Devices {
				if j != i {
					x.local[i].savedPeers[d.Key] = d
				}
			}
		}
	}
	x.all()
	return x
}
func (x *lab) send(cert tls.Certificate, ip, tail, key string, p Packet) (Packet, error) {
	for _, a := range x.core {
		if a.self.IP == ip {
			client, server := net.Pipe()
			x.wg.Add(1)
			go func() { defer x.wg.Done(); a.serve(server, p.From.IP) }()
			req, e := exchange(client, cert, ip, tail, key, p)
			return req, e
		}
	}
	return Packet{}, denied
}
func (x *lab) online(nums ...int) {
	x.wg.Wait()
	for _, s := range x.local {
		s.net.Available = map[string]string{}
	}
	for _, i := range nums {
		for _, j := range nums {
			if i != j {
				s, d := x.local[i], x.local[j].self
				s.net.Available[d.IP] = d.TailID
			}
		}
	}
	for _, a := range x.core {
		must(x.t, a.refresh())
	}
}
func (x *lab) all() {
	nums := make([]int, len(x.core))
	for i := range nums {
		nums[i] = i
	}
	x.online(nums...)
}
func (x *lab) admit(seed, guest int, invite bool) {
	t := x.t
	t.Helper()
	sender, receiver := x.core[guest], x.core[seed]
	if invite {
		sender, receiver = receiver, sender
	}
	must(t, sender.action(Command{Action: "join", IP: receiver.self.IP}))
	sender.contact()
	a, b := sender.view(), receiver.view()
	if a.Code == "" || a.Code != b.Code || a.Request != b.Request {
		t.Fatal("missing comparison code", invite, a.Notice, b.Notice)
	}
	if sender.action(Command{Action: "approve", Request: a.Request, Code: "0000"}) == nil {
		t.Fatal("wrong confirmation")
	}
	must(t, sender.action(Command{Action: "approve", Request: a.Request, Code: a.Code}))
	sender.contact()
	if x.core[guest].joined || x.core[seed].idx.has(x.core[guest].self) {
		t.Fatal("one-sided enrollment")
	}
	must(t, receiver.action(Command{Action: "approve", Request: b.Request, Code: b.Code}))
	sender.contact()
	sender.contact()
	if !x.core[guest].joined || !x.core[seed].idx.has(x.core[guest].self) {
		t.Fatal("did not commit", sender.view().Notice, receiver.view().Notice)
	}
}
func (x *lab) round(nums ...int) {
	for _, i := range nums {
		x.core[i].syncAll()
	}
	for _, i := range nums {
		a := x.core[i]
		a.tried = map[string]time.Time{}
		a.reconcileAll()
	}
	x.wg.Wait()
}
func (x *lab) directions(t *testing.T, nums ...int) {
	t.Helper()
	for _, i := range nums {
		a := x.core[i]
		for _, j := range nums {
			if i == j {
				continue
			}
			d := x.core[j].self
			if !a.idx.has(d) || a.book.Links[d.Key] != (Journal{true, true, true}) || x.local[i].verify(d) != nil {
				t.Fatalf("unit %d -> %d incomplete %+v, problems %v", i, j, a.book.Links[d.Key], a.issues)
			}
		}
	}
}
func TestEitherSideSingleSurvivorAndCatchUp(t *testing.T) {
	for _, invite := range []bool{false, true} {
		t.Run(fmt.Sprintf("invitation-%v", invite), func(t *testing.T) {
			x := testLab(t, 7)
			x.online(1, 7)
			x.admit(1, 7, invite)
			x.round(1, 7)
			x.round(1, 7)
			x.directions(t, 1, 7)
			if len(x.core[0].idx.peers()) != 7 {
				t.Fatal("offline changed")
			}
			// Even the admitting PC can go away. The new member carries
			// the approved record and can reach the next returning PC.
			x.online(2, 7)
			x.round(7, 2)
			x.round(7, 2)
			x.directions(t, 2, 7)
			x.all()
			nums := []int{0, 1, 2, 3, 4, 5, 6, 7}
			for i := 0; i < 3; i++ {
				x.round(nums...)
			}
			x.directions(t, nums...)
			for i, s := range x.local {
				expect := 1
				if i == 7 {
					expect = 7
				} else if i > 7 {
					expect = 0
				}
				if s.adds != expect || s.offers != expect {
					t.Fatalf("unexpected repair %d adds=%d offers=%d", i, s.adds, s.offers)
				}
				if i <= 7 {
					data, e := os.ReadFile(filepath.Join(x.core[i].dir, stateFile))
					must(t, e)
					if strings.Contains(string(data), "orca://") || strings.Contains(string(data), "mock") || strings.Contains(string(data), enc.EncodeToString(x.core[i].key.Seed())) {
						t.Fatal("private data persisted")
					}
				}
			}
		})
	}
}

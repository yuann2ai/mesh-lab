package main

import (
	"bytes"
	"crypto/ed25519"
	"crypto/tls"
	"os"
	"path/filepath"
	"sync"
	"time"
)

type Agent struct {
	mu         sync.Mutex
	cfg        Settings
	dir        string
	key        ed25519.PrivateKey
	local      Backend
	send       exchangeFunc
	cert       tls.Certificate
	self       Device
	network    Network
	refreshed  time.Time
	book       Book
	idx        Index
	joined     bool
	paused     bool
	listening  bool
	pending    *meeting
	cooldown   map[string]time.Time
	seen       map[string]time.Time
	tried      map[string]time.Time
	verified   map[string]time.Time
	issues     map[string]string
	candidates []string
	observed   map[string]string
	busy       bool
	lease      string
	until      time.Time
	problem    string
	notice     string
	wake       chan struct{}
	onChange   chan struct{}
}

func newAgent(dir string, c Settings, key ed25519.PrivateKey, l Backend) (*Agent, error) {
	a := &Agent{cfg: c, dir: dir, key: key, local: l, send: tcp(c.Port), wake: make(chan struct{}, 1), onChange: make(chan struct{}, 1),
		cooldown: map[string]time.Time{}, seen: map[string]time.Time{}, tried: map[string]time.Time{}, verified: map[string]time.Time{}, issues: map[string]string{}}
	if !c.valid() || len(key) != ed25519.PrivateKeySize {
		return nil, denied
	}
	var b Book
	if e := load(filepath.Join(dir, stateFile), &b); os.IsNotExist(e) {
		return a, nil
	} else if e != nil {
		return nil, e
	}
	idx, e := b.Policy.index(b.Changes)
	if e != nil || idx.members[keyOf(key)].Name != c.Name || b.Links == nil {
		return nil, denied
	}
	a.book = b
	a.idx = idx
	a.joined = true
	return a, nil
}
func signal(ch chan struct{}) {
	select {
	case ch <- struct{}{}:
	default:
	}
}
func (a *Agent) changed() { signal(a.onChange) }
func (a *Agent) kick()    { signal(a.wake); a.changed() }

// Called with mu held. A write failure leaves the published state unchanged.
func (a *Agent) commit(b Book, idx Index) error {
	if e := save(filepath.Join(a.dir, stateFile), b); e != nil {
		return e
	}
	a.book = b
	a.idx = idx
	a.joined = true
	if !idx.has(a.self) {
		a.pending = nil
		a.notice = "blocked"
	}
	a.changed()
	return nil
}
func (a *Agent) updateLink(d Device, j Journal) error {
	if !a.idx.has(a.self) || !a.idx.has(d) {
		return denied
	}
	if a.book.Links[d.Key] == j {
		return nil
	}
	b := a.book
	b.Links = make(map[string]Journal, len(a.book.Links)+1)
	for k, v := range a.book.Links {
		b.Links[k] = v
	}
	b.Links[d.Key] = j
	return a.commit(b, a.idx)
}
func (a *Agent) refresh() error {
	n, e := a.local.network()
	installation, ce := a.local.identity()
	a.mu.Lock()
	defer a.mu.Unlock()
	a.refreshed = time.Time{}
	a.problem = "network"
	if e != nil {
		return denied
	}
	a.problem = "orca"
	if ce != nil {
		return denied
	}
	d := Device{Pin{a.cfg.Name, n.IP, installation, n.OwnID}, keyOf(a.key)}
	a.problem = "identity"
	if !d.valid() || (a.joined && a.idx.members[d.Key] != d) {
		return denied
	}
	if a.self != d || a.cert.Leaf == nil || time.Until(a.cert.Leaf.NotAfter) < 24*time.Hour {
		cert, e := certificate(a.key, n.IP)
		if e != nil {
			return e
		}
		a.cert = cert
		a.pending = nil
	}
	a.network = n
	a.self = d
	a.refreshed = time.Now()
	a.problem = ""
	if a.joined && !a.idx.has(a.self) {
		a.problem = "blocked"
		return denied
	}
	return nil
}
func (a *Agent) ready() bool {
	return !a.paused && time.Since(a.refreshed) < 65*time.Second && (!a.joined || a.idx.has(a.self))
}
func (a *Agent) destination(ip string) (string, tls.Certificate, bool) {
	id := a.network.Available[ip]
	ok := a.ready() && ipOK(ip) && id != "" && ip != a.self.IP && !a.book.Policy.excluded(id)
	if a.joined && a.idx.blocked(Device{Pin: Pin{TailID: id}}) {
		ok = false
	}
	return id, a.cert, ok
}
func (a *Agent) authorized(d Device) bool {
	id, _, ok := a.destination(d.IP)
	return ok && id == d.TailID && a.joined && a.idx.has(d)
}

// A probe exposes only the responder's public deployment certificate to
// a device that knows this group's digest. The roster requires membership.
func (a *Agent) seedProof(d Device) (Changes, error) {
	if !a.idx.registrars[d.Key] || !a.idx.has(d) {
		return Changes{}, denied
	}
	for _, v := range a.book.Grants {
		if v.Member == d && v.Issuer == a.book.Policy.Root {
			return Changes{Grants: []Grant{v}}, nil
		}
	}
	return Changes{}, denied
}
func (a *Agent) accept(from Device, delta Changes, probe bool) error {
	p := a.book.Policy
	if !a.joined || !from.valid() || from.collides(a.self) || a.idx.blocked(from) {
		return denied
	}
	if probe && (!p.role(from.Pin) || len(delta.Grants) != 1 || delta.Grants[0].Member != from || len(delta.Blocks) != 0) {
		return denied
	}
	if len(delta.Grants) > 2*maxNodes || len(delta.Blocks) > 2*maxNodes {
		return denied
	}
	combined, i, e := mergeRecords(p, a.book.Changes, delta)
	if e != nil {
		return e
	}
	if !i.has(from) {
		return denied
	}
	if !bytes.Equal(message(combined), message(a.book.Changes)) {
		b := a.book
		b.Changes = combined
		if e := a.commit(b, i); e != nil {
			return e
		}
		a.kick()
	}
	if !i.has(a.self) {
		return denied
	}
	return nil
}
func (a *Agent) receive(p Packet) (Packet, error) {
	a.mu.Lock()
	defer a.mu.Unlock()
	d := p.From
	id, _, ok := a.destination(d.IP)
	if !ok || !d.valid() || d.collides(a.self) || id != d.TailID {
		return Packet{}, denied
	}
	out := Packet{Op: p.Op, From: a.self, Group: p.Group}
	if p.Op == "meet" && p.Intro != nil && p.Group == "" {
		v, e := a.meet(d, *p.Intro, true)
		out.Intro = &v
		return out, e
	}
	if !a.joined || p.Group != a.book.Policy.group() || p.Intro != nil || p.Link != "" {
		return Packet{}, denied
	}
	switch p.Op {
	case "probe":
		if p.Update != nil || !a.book.Policy.admissible(d) || a.idx.blocked(d) {
			return Packet{}, denied
		}
		proof, e := a.seedProof(a.self)
		out.Update = &proof
		return out, e
	case "sync":
		if p.Update == nil {
			return Packet{}, denied
		}
		if e := a.accept(d, *p.Update, false); e != nil {
			return Packet{}, e
		}
		a.seen[d.Key] = time.Now()
		if a.pending != nil && a.pending.peer == d {
			a.pending = nil
		}
		changes := a.book.Changes
		out.Update = &changes
	case "offer", "ack":
		if p.Update != nil || !a.authorized(d) {
			return Packet{}, denied
		}
		if p.Op == "ack" {
			j := a.book.Links[d.Key]
			j.Acknowledged = true
			if e := a.updateLink(d, j); e != nil {
				return Packet{}, e
			}
			if a.lease == d.Key {
				a.lease = ""
				a.until = time.Time{}
			}
			a.kick()
		} else {
			if !a.canPair(d) || (a.first(d) && !a.book.Links[d.Key].Checked) || a.busy || a.book.Links[d.Key].Acknowledged || (time.Now().Before(a.until) && a.lease != d.Key) {
				return Packet{}, denied
			}
			// Hold a short reservation so different peers do not consume
			// the same single-use Orca offer. Do not retain the offer.
			a.busy = true
			a.lease = d.Key
			a.until = time.Now().Add(90 * time.Second)
			me := a.self
			a.mu.Unlock()
			link, e := a.local.offer(me.IP)
			a.mu.Lock()
			a.busy = false
			if e != nil || !a.authorized(d) || a.self != me || a.book.Links[d.Key].Acknowledged || !offerFor(link, me.IP, me.Installation) {
				return Packet{}, denied
			}
			out.Link = link
		}
	default:
		return Packet{}, denied
	}
	return out, nil
}

// All network operations use an exact peer address and never hold mu during IO.
func (a *Agent) call(d Device, op string) (Packet, error) {
	a.mu.Lock()
	id, cert, ok := a.destination(d.IP)
	if !ok || id != d.TailID || !a.joined || (op == "probe" && (!a.book.Policy.role(d.Pin) || d.Key != "")) || (op != "probe" && !a.idx.has(d)) {
		a.mu.Unlock()
		return Packet{}, denied
	}
	req := Packet{Op: op, From: a.self, Group: a.book.Policy.group()}
	if op == "sync" {
		delta := a.book.Changes
		req.Update = &delta
	}
	a.mu.Unlock()
	resp, e := a.send(cert, d.IP, id, d.Key, req)
	if e != nil || resp.From.Pin != d.Pin || (op != "probe" && resp.From != d) {
		return Packet{}, denied
	}
	a.mu.Lock()
	defer a.mu.Unlock()
	now, _, ok := a.destination(d.IP)
	if !ok || now != id || a.self != req.From || a.book.Policy.group() != req.Group {
		return Packet{}, denied
	}
	if op == "probe" || op == "sync" {
		if resp.Update == nil {
			return Packet{}, denied
		}
		if e := a.accept(resp.From, *resp.Update, op == "probe"); e != nil {
			return Packet{}, e
		}
		if op == "sync" {
			a.seen[d.Key] = time.Now()
			if a.pending != nil && a.pending.peer == d {
				a.pending = nil
			}
		}
	} else if !a.authorized(d) {
		return Packet{}, denied
	}
	return resp, nil
}

package main

import (
	"crypto/rand"
	"encoding/hex"
	"strings"
	"time"
)

// A candidate never receives a roster before local approval at both ends.
// The displayed check value binds the two identities and a fresh request.
type Introduction struct {
	ID       string      `json:"request"`
	Group    string      `json:"group,omitempty"`
	Consent  string      `json:"consent,omitempty"`
	Accepted *Enrollment `json:"accepted,omitempty"`
	Decline  bool        `json:"decline,omitempty"`
	Done     bool        `json:"done,omitempty"`
}
type Enrollment struct {
	Policy  Policy  `json:"policy"`
	Changes Changes `json:"changes"`
}
type meeting struct {
	id, ip, tail, group, consent                     string
	peer                                             Device
	start                                            time.Time
	requested, registrar, approved, rejected, issued bool
}

func (m *meeting) code(me Device) string {
	if !m.peer.valid() || m.group == "" {
		return ""
	}
	seed, newcomer := me, m.peer
	if !m.registrar {
		seed, newcomer = newcomer, seed
	}
	s := hash(message([]any{"Orca Mesh 2 confirmation", m.id, m.group, seed, newcomer}))
	return strings.ToUpper(s[:4] + "-" + s[4:8] + "-" + s[8:12])
}
func (a *Agent) expired() {
	if m := a.pending; m != nil && time.Since(m.start) > 10*time.Minute {
		a.pending = nil
		a.notice = "expired"
		a.changed()
	}
}
func (a *Agent) start(ip string) error {
	a.expired()
	t, _, ok := a.destination(ip)
	if !ok || a.pending != nil || (a.joined && !a.idx.registrars[a.self.Key]) {
		return denied
	}
	if a.joined {
		for _, p := range a.book.Policy.Seeds {
			if p.IP == ip || p.TailID == t {
				return denied
			}
		}
	}
	var id [32]byte
	if _, e := rand.Read(id[:]); e != nil {
		return e
	}
	m := &meeting{id: hex.EncodeToString(id[:]), ip: ip, tail: t, requested: true, registrar: a.joined, start: time.Now()}
	if a.joined {
		m.group = a.book.Policy.group()
	}
	a.pending = m
	a.notice = "contact"
	a.kick()
	return nil
}
func (a *Agent) present(m *meeting) Introduction {
	v := Introduction{ID: m.id, Group: m.group, Decline: m.rejected}
	if m.rejected {
		return v
	}
	if m.registrar {
		if m.issued && a.idx.has(m.peer) {
			v.Accepted = &Enrollment{a.book.Policy, a.book.Changes}
		}
	} else if m.approved {
		v.Consent = m.consent
		v.Done = a.joined
	}
	return v
}
func (a *Agent) approveMeeting(id, code string) error {
	a.expired()
	m := a.pending
	if m == nil || !a.ready() || m.rejected || m.approved || m.id != id || m.code(a.self) != code || code == "" {
		return denied
	}
	if t, _, ok := a.destination(m.ip); !ok || t != m.tail {
		return denied
	}
	if !m.registrar {
		m.consent = sign(a.key, consentPayload(m.group, a.self))
	}
	m.approved = true
	a.notice = "waiting"
	a.kick()
	return a.issue(m)
}
func (a *Agent) decline(id string) error {
	m := a.pending
	if m == nil || m.id != id || m.issued || m.approved {
		return denied
	}
	m.rejected = true
	a.cooldown[m.ip] = time.Now().Add(time.Minute)
	a.notice = "declined"
	a.kick()
	return nil
}
func (a *Agent) issue(m *meeting) error {
	if !m.registrar || !m.approved || m.consent == "" || m.issued {
		return nil
	}
	if !a.idx.registrars[a.self.Key] || a.idx.blocked(m.peer) || !a.book.Policy.admissible(m.peer) || a.book.Policy.role(m.peer.Pin) {
		return denied
	}
	g := approve(a.key, m.group, m.peer, m.consent)
	next, i, e := mergeRecords(a.book.Policy, a.book.Changes, Changes{Grants: []Grant{g}})
	if e != nil {
		return e
	}
	b := a.book
	b.Changes = next
	if e := a.commit(b, i); e != nil {
		return e
	}
	m.issued = true
	a.notice = "joined"
	a.kick()
	return nil
}
func (a *Agent) install(in Enrollment, m *meeting) error {
	if a.joined || !m.approved || m.registrar || m.group != in.Policy.group() || in.Policy.role(a.self.Pin) {
		return denied
	}
	changes, idx, e := mergeRecords(in.Policy, Changes{}, in.Changes)
	if e != nil || !idx.has(m.peer) || !idx.registrars[m.peer.Key] || !idx.has(a.self) {
		return denied
	}
	found := false
	for _, v := range changes.Grants {
		if v.Member == a.self && v.Issuer == m.peer.Key && v.Consent == m.consent {
			found = true
		}
	}
	if !found {
		return denied
	}
	if e := a.commit(Book{in.Policy, changes, map[string]Journal{}}, idx); e != nil {
		return e
	}
	a.notice = "joined"
	a.kick()
	return nil
}
func (a *Agent) meet(d Device, v Introduction, inbound bool) (Introduction, error) {
	a.expired()
	if !tagRE.MatchString(v.ID) || !d.valid() || d.collides(a.self) || !a.ready() {
		return Introduction{}, denied
	}
	m := a.pending
	// If both ends noticed the same registration, keep the lower request
	// ID, but never supersede an identity already displayed for review.
	if m != nil && inbound && m.requested && m.ip == d.IP && m.tail == d.TailID && m.peer.Key == "" && !m.rejected && v.ID < m.id {
		m = nil
	}
	if m == nil {
		if !inbound || time.Now().Before(a.cooldown[d.IP]) || v.Done || v.Decline || v.Consent != "" || v.Accepted != nil {
			return Introduction{}, denied
		}
		if a.joined && (!a.idx.registrars[a.self.Key] || v.Group != "") {
			return Introduction{}, denied
		}
		if !a.joined && !tagRE.MatchString(v.Group) {
			return Introduction{}, denied
		}
		m = &meeting{id: v.ID, ip: d.IP, tail: d.TailID, start: time.Now(), registrar: a.joined}
		if a.joined {
			m.group = a.book.Policy.group()
		}
	}
	if m.requested == inbound || m.id != v.ID || m.ip != d.IP || m.tail != d.TailID || (m.peer.Key != "" && m.peer != d) {
		return Introduction{}, denied
	}
	if m.registrar {
		if !a.joined || !a.idx.registrars[a.self.Key] || !a.book.Policy.admissible(d) || a.book.Policy.role(d.Pin) || a.idx.blocked(d) ||
			(v.Group != "" && v.Group != m.group) || v.Accepted != nil {
			return Introduction{}, denied
		}
		for _, p := range a.idx.peers() {
			if p != d && p.collides(d) {
				return Introduction{}, incompatible
			}
		}
		if v.Consent != "" && !validSignature(d.Key, consentPayload(m.group, d), v.Consent) {
			return Introduction{}, denied
		}
	} else {
		if a.joined || !tagRE.MatchString(v.Group) || (m.group != "" && m.group != v.Group) || v.Consent != "" || v.Done {
			return Introduction{}, denied
		}
		m.group = v.Group
	}
	if v.Decline || m.rejected {
		a.pending = nil
		a.notice = "declined"
		a.changed()
		return Introduction{ID: m.id, Group: m.group, Decline: true}, nil
	}
	if m.peer.Key == "" {
		if expected := a.observed[d.IP]; expected != "" && expected != d.Installation {
			return Introduction{}, denied
		}
		m.peer = d
		a.notice = "review"
		a.changed()
	}
	a.pending = m
	if m.registrar {
		if v.Consent != "" {
			m.consent = v.Consent
		}
		if e := a.issue(m); e != nil {
			return Introduction{}, e
		}
		if m.issued && v.Done {
			a.pending = nil
			a.changed()
		}
	} else if v.Accepted != nil {
		if e := a.install(*v.Accepted, m); e != nil {
			return Introduction{}, e
		}
		a.pending = nil
	}
	return a.present(m), nil
}
func (a *Agent) contact() {
	a.mu.Lock()
	a.expired()
	m := a.pending
	if m == nil || !m.requested {
		a.mu.Unlock()
		return
	}
	t, cert, ok := a.destination(m.ip)
	if !ok || m.tail != t {
		a.mu.Unlock()
		return
	}
	info := a.present(m)
	key, ip := m.peer.Key, m.ip
	packet := Packet{Op: "meet", From: a.self, Intro: &info}
	a.mu.Unlock()
	out, e := a.send(cert, ip, t, key, packet)
	a.mu.Lock()
	defer a.mu.Unlock()
	if a.pending != m {
		return
	}
	if m.rejected {
		a.pending = nil
		a.changed()
		return
	}
	if e != nil || out.Intro == nil || out.From.IP != ip || out.From.TailID != t || a.self != packet.From {
		if m.peer.Key == "" {
			a.notice = "unreachable"
		}
		return
	}
	if _, e = a.meet(out.From, *out.Intro, false); e != nil {
		a.notice = "invalid"
		a.changed()
	}
}
func (a *Agent) revoke(key string) error {
	d := a.idx.members[key]
	if !a.ready() || !a.joined || !a.idx.has(d) || !a.idx.registrars[a.self.Key] || a.idx.registrars[key] {
		return denied
	}
	b := a.book
	changes, i, e := mergeRecords(b.Policy, b.Changes, Changes{Blocks: []Block{block(a.key, b.Policy.group(), d)}})
	if e != nil {
		return e
	}
	b.Changes = changes
	if e := a.commit(b, i); e != nil {
		return e
	}
	if a.pending != nil && a.pending.peer == d {
		a.pending = nil
	}
	a.notice = "revoked"
	a.kick()
	return nil
}

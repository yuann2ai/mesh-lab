package main

import (
	"sort"
	"sync"
	"time"
)

// Look only at Orca servers the user saved. A change can start a review,
// never a grant. Existing members and excluded devices are never invited.
func (a *Agent) registrations(rows []Row) {
	a.mu.Lock()
	defer a.mu.Unlock()
	a.candidates = nil
	if !a.ready() || (a.joined && !a.idx.registrars[a.self.Key]) {
		return
	}
	known := map[string]bool{}
	for _, s := range a.book.Policy.Seeds {
		known[s.Installation] = true
	}
	for _, d := range a.idx.members {
		known[d.Installation] = true
	}
	next := map[string]string{}
	var additions []string
	for _, r := range rows {
		ip := endpoint(r)
		if !idRE.MatchString(r.InstallationID) || known[r.InstallationID] || !ipOK(ip) {
			continue
		}
		t, _, ok := a.destination(ip)
		if !ok {
			continue
		}
		if a.joined {
			allow := true
			for _, s := range a.book.Policy.Seeds {
				if s.TailID == t || s.IP == ip {
					allow = false
				}
			}
			if !allow {
				continue
			}
		}
		a.candidates = append(a.candidates, ip)
		next[ip] = r.InstallationID
		if a.observed != nil && a.observed[ip] != r.InstallationID {
			additions = append(additions, ip)
		}
	}
	sort.Strings(a.candidates)
	a.observed = next
	if len(additions) == 1 && a.pending == nil && time.Now().After(a.cooldown[additions[0]]) {
		a.start(additions[0])
	}
}
func (a *Agent) canPair(d Device) bool {
	if !a.authorized(d) {
		return false
	}
	// Never rotate or repair the original owner's links.
	if a.idx.registrars[d.Key] && a.idx.registrars[a.self.Key] {
		return false
	}
	return true
}

// Existing registrar -> newcomer first. Confirm that direction before the
// reverse. Other members use a deterministic ordering to avoid deadlocks.
func (a *Agent) first(d Device) bool {
	mine, other := a.idx.registrars[a.self.Key], a.idx.registrars[d.Key]
	if mine != other {
		return mine
	}
	return a.self.Key < d.Key
}
func (a *Agent) reconcile(d Device) error {
	a.mu.Lock()
	j := a.book.Links[d.Key]
	can := a.canPair(d)
	start := a.first(d) || j.Acknowledged
	ready := a.authorized(d) && time.Since(a.seen[d.Key]) < 75*time.Second
	fresh := time.Since(a.verified[d.Key]) < 10*time.Minute
	me := a.self
	a.mu.Unlock()
	if !ready {
		return denied
	}
	if !j.Checked || !fresh {
		if !start && !j.Checked {
			return nil
		}
		// A prior successful check is a durable stop against re-pairing a
		// link that the user subsequently removed, even after a restart.
		err := a.local.verify(d)
		if err == missing && can && !j.Checked {
			reply, e := a.call(d, "offer")
			if e != nil || !offerFor(reply.Link, d.IP, d.Installation) {
				return denied
			}
			a.mu.Lock()
			still := a.canPair(d) && a.self == me && !a.book.Links[d.Key].Checked
			a.mu.Unlock()
			if !still {
				return denied
			}
			if e := a.local.add(d, reply.Link); e != nil {
				return e
			}
			err = a.local.verify(d)
		}
		if err != nil {
			return err
		}
		a.mu.Lock()
		if !a.authorized(d) || a.self != me {
			a.mu.Unlock()
			return denied
		}
		j = a.book.Links[d.Key]
		j.Checked = true
		e := a.updateLink(d, j)
		if e == nil {
			a.verified[d.Key] = time.Now()
		}
		a.mu.Unlock()
		if e != nil {
			return e
		}
	}
	if !j.Confirmed {
		if _, err := a.call(d, "ack"); err != nil {
			return err
		}
		a.mu.Lock()
		defer a.mu.Unlock()
		if !a.authorized(d) {
			return denied
		}
		j = a.book.Links[d.Key]
		j.Confirmed = true
		return a.updateLink(d, j)
	}
	return nil
}
func (a *Agent) targets() []Device {
	a.mu.Lock()
	defer a.mu.Unlock()
	if !a.joined || !a.ready() {
		return nil
	}
	known := map[Pin]bool{}
	var list []Device
	for _, d := range a.idx.peers() {
		known[d.Pin] = true
		if d != a.self && a.authorized(d) {
			list = append(list, d)
		}
	}
	for _, s := range a.book.Policy.Seeds {
		if !known[s] && a.network.Available[s.IP] == s.TailID {
			list = append(list, Device{Pin: s})
		}
	}
	// The primary is preferred for catch-up. No step waits for it.
	sort.SliceStable(list, func(i, j int) bool {
		return list[i].Name == a.book.Policy.Primary && list[j].Name != a.book.Policy.Primary
	})
	return list
}
func (a *Agent) syncAll() {
	slots := make(chan struct{}, 4)
	var wg sync.WaitGroup
	for _, d := range a.targets() {
		slots <- struct{}{}
		wg.Add(1)
		go func(d Device) {
			defer func() { <-slots; wg.Done() }()
			var e error
			if d.Key == "" {
				var reply Packet
				reply, e = a.call(d, "probe")
				if e == nil {
					d = reply.From
				}
			}
			if e == nil {
				_, e = a.call(d, "sync")
			}
			a.mu.Lock()
			if e != nil {
				a.issues[d.IP] = "sync"
			} else if a.issues[d.IP] == "sync" {
				delete(a.issues, d.IP)
			}
			a.mu.Unlock()
		}(d)
	}
	wg.Wait()
}
func (a *Agent) reconcileAll() {
	for _, d := range a.targets() {
		if d.Key == "" {
			continue
		}
		a.mu.Lock()
		if time.Since(a.seen[d.Key]) >= 75*time.Second || time.Since(a.tried[d.Key]) < 8*time.Second {
			a.mu.Unlock()
			continue
		}
		a.tried[d.Key] = time.Now()
		a.mu.Unlock()
		e := a.reconcile(d)
		a.mu.Lock()
		if e != nil {
			a.issues[d.IP] = "verify"
		} else if a.issues[d.IP] == "verify" {
			delete(a.issues, d.IP)
		}
		a.mu.Unlock()
		a.changed()
	}
}

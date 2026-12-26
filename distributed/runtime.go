package main

import (
	"bufio"
	"io"
	"net"
	"path/filepath"
	"time"
)

type Health struct {
	Version   int    `json:"version"`
	At        int64  `json:"at"`
	State     string `json:"state"`
	Listening bool   `json:"listening"`
	Joined    bool   `json:"joined"`
	Registrar bool   `json:"registrar"`
	Seats     int    `json:"seats"`
	Members   int    `json:"members"`
	Online    int    `json:"online"`
	Outbound  int    `json:"outbound"`
	Inbound   int    `json:"inbound"`
	Verified  int    `json:"verified"`
	Issues    int    `json:"issues"`
	Pending   bool   `json:"pending"`
}
type Guest struct {
	Name string `json:"name"`
	Key  string `json:"key"`
}
type View struct {
	Health
	Name       string   `json:"name"`
	Address    string   `json:"address"`
	Notice     string   `json:"notice"`
	Candidates []string `json:"candidates,omitempty"`
	Guests     []Guest  `json:"guests,omitempty"`
	Request    string   `json:"request,omitempty"`
	Code       string   `json:"code,omitempty"`
	Peer       string   `json:"peer,omitempty"`
	Approved   bool     `json:"approved"`
	Issued     bool     `json:"issued"`
}

func (a *Agent) view() View {
	a.mu.Lock()
	defer a.mu.Unlock()
	a.expired()
	h := Health{Version: version, At: time.Now().Unix(), State: "ready", Listening: a.listening, Joined: a.joined, Registrar: a.idx.registrars[a.self.Key]}
	switch {
	case a.paused:
		h.State = "paused"
	case a.problem != "":
		h.State = a.problem
	case !a.ready():
		h.State = "waiting"
	case !a.listening:
		h.State = "listen"
	case !a.joined:
		h.State = "new"
	}
	v := View{Health: h, Name: a.cfg.Name, Address: a.self.IP, Notice: a.notice, Candidates: a.candidates}
	v.Seats = len(a.book.Policy.Seeds)
	for _, d := range a.idx.peers() {
		v.Members++
		if !a.idx.registrars[d.Key] {
			v.Seats++
			if v.Registrar {
				v.Guests = append(v.Guests, Guest{d.Name, d.Key})
			}
		}
		if d == a.self || !a.authorized(d) || time.Since(a.seen[d.Key]) >= 75*time.Second {
			continue
		}
		v.Online++
		j := a.book.Links[d.Key]
		if j.Checked && j.Confirmed {
			v.Outbound++
		}
		if j.Acknowledged {
			v.Inbound++
		}
		if time.Since(a.verified[d.Key]) < 12*time.Minute {
			v.Verified++
		}
	}
	for ip := range a.issues {
		if _, _, ok := a.destination(ip); ok {
			v.Issues++
		}
	}
	if m := a.pending; m != nil && !m.rejected {
		v.Pending = true
		v.Approved = m.approved
		v.Issued = m.issued
		v.Request = m.id
		v.Peer = m.peer.Name + "  " + m.ip
		v.Code = m.code(a.self)
	}
	return v
}

type Command struct {
	Action  string `json:"action"`
	IP      string `json:"ip,omitempty"`
	Request string `json:"request,omitempty"`
	Code    string `json:"code,omitempty"`
	Key     string `json:"key,omitempty"`
}

func (a *Agent) action(c Command) error {
	a.mu.Lock()
	defer a.mu.Unlock()
	switch c.Action {
	case "join":
		return a.start(c.IP)
	case "approve":
		return a.approveMeeting(c.Request, c.Code)
	case "decline":
		return a.decline(c.Request)
	case "block":
		return a.revoke(c.Key)
	case "pause":
		a.paused = true
		a.pending = nil
	case "resume":
		a.paused = false
		a.refreshed = time.Time{}
	case "refresh":
	default:
		return denied
	}
	a.notice = ""
	a.kick()
	return nil
}
func (a *Agent) listen(l net.Listener, stop <-chan struct{}) {
	slots := make(chan struct{}, 10)
	for {
		c, e := l.Accept()
		if e != nil {
			return
		}
		select {
		case slots <- struct{}{}:
			go func() {
				defer func() { <-slots }()
				a.serve(c, c.RemoteAddr().(*net.TCPAddr).IP.String())
			}()
		case <-stop:
			c.Close()
			return
		default:
			c.Close()
		}
	}
}
func (a *Agent) watch(stop <-chan struct{}, syncNow chan struct{}) {
	var listener net.Listener
	closeSocket := func() {
		if listener != nil {
			listener.Close()
			listener = nil
		}
	}
	defer closeSocket()
	tick := time.NewTicker(20 * time.Second)
	defer tick.Stop()
	for {
		a.mu.Lock()
		paused := a.paused
		a.mu.Unlock()
		if paused || a.refresh() != nil {
			closeSocket()
		} else {
			a.mu.Lock()
			target := address(a.self.IP, a.cfg.Port)
			a.mu.Unlock()
			if listener != nil && listener.Addr().String() != target {
				closeSocket()
			}
			if listener == nil {
				var e error
				listener, e = net.Listen("tcp4", target)
				if e == nil {
					go a.listen(listener, stop)
				}
			}
			if rows, e := a.local.saved(); e == nil {
				a.registrations(rows)
			}
			signal(syncNow)
		}
		a.mu.Lock()
		a.listening = listener != nil
		a.mu.Unlock()
		a.changed()
		select {
		case <-stop:
			return
		case <-tick.C:
		case <-a.wake:
		}
	}
}
func (a *Agent) run(scanner *bufio.Scanner, out io.Writer) error {
	stop := make(chan struct{})
	defer close(stop)
	syncNow := make(chan struct{}, 1)
	links := make(chan struct{}, 1)
	input := make(chan []byte)
	go func() {
		defer close(input)
		for scanner.Scan() {
			data := append([]byte(nil), scanner.Bytes()...)
			select {
			case <-stop:
				return
			case input <- data:
			}
		}
	}()
	go a.watch(stop, syncNow)
	go func() {
		for {
			select {
			case <-stop:
				return
			case <-syncNow:
				a.syncAll()
				a.changed()
				signal(links)
			}
		}
	}()
	go func() {
		for {
			select {
			case <-stop:
				return
			case <-links:
				a.reconcileAll()
			}
		}
	}()
	go func() {
		tick := time.NewTicker(3 * time.Second)
		defer tick.Stop()
		for {
			select {
			case <-stop:
				return
			case <-tick.C:
				a.contact()
			}
		}
	}()
	tick := time.NewTicker(12 * time.Second)
	defer tick.Stop()
	var last Health
	defer func() {
		save(filepath.Join(a.dir, "health.json"), Health{Version: version, State: "stopped", At: time.Now().Unix()})
	}()
	for {
		v := a.view()
		if v.Health != last {
			if e := save(filepath.Join(a.dir, "health.json"), v.Health); e != nil {
				v.State = "storage"
			} else {
				last = v.Health
			}
		}
		if _, e := out.Write(append(message(v), '\n')); e != nil {
			return e
		}
		select {
		case <-a.onChange:
		case <-tick.C:
		case data, ok := <-input:
			if !ok {
				return nil
			}
			var c Command
			if strictly(data, &c) != nil {
				continue
			}
			if c.Action == "quit" {
				return nil
			}
			if a.action(c) != nil {
				a.mu.Lock()
				a.notice = "invalid"
				a.mu.Unlock()
			}
		}
	}
}

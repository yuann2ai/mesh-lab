package main

import (
	"bufio"
	"crypto/ed25519"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
)

func openClient(dir string) (*Agent, error) {
	var cfg Settings
	if load(filepath.Join(dir, settingsFile), &cfg) != nil || !cfg.valid() {
		return nil, denied
	}
	k, e := localKey(filepath.Join(dir, identityFile), false)
	if e != nil {
		return nil, e
	}
	return newAgent(dir, cfg, k, Local{cfg})
}
func initialize(dir, name string) (*Agent, error) {
	var cfg Settings
	f := filepath.Join(dir, settingsFile)
	if e := load(f, &cfg); os.IsNotExist(e) {
		if _, e = os.Lstat(filepath.Join(dir, stateFile)); !os.IsNotExist(e) {
			return nil, denied
		}
		cfg, e = localSettings(name)
		if e != nil {
			return nil, e
		}
		if e = save(f, cfg); e != nil {
			return nil, e
		}
	} else if e != nil || cfg.Name != name || !cfg.valid() {
		return nil, denied
	}
	if _, e := os.Lstat(filepath.Join(dir, stateFile)); os.IsNotExist(e) {
		if _, e = localKey(filepath.Join(dir, identityFile), true); e != nil {
			return nil, e
		}
	}
	return openClient(dir)
}

// Offline provisioning is completely separate from the network protocol.
// Keep the authority directory private. Certify only the public identities
// checked by the owner during deployment. Never ship authority.key.
type Plan struct {
	Primary string   `json:"primary"`
	Seeds   []Pin    `json:"registrars"`
	Deny    []string `json:"excluded_fingerprints,omitempty"`
	Devices []Device `json:"devices"`
}

func certify(authority ed25519.PrivateKey, plan Plan) (Book, error) {
	p := Policy{version, keyOf(authority), plan.Primary, plan.Seeds, plan.Deny}
	if !p.ok() || len(plan.Devices) == 0 {
		return Book{}, denied
	}
	var c Changes
	for _, d := range plan.Devices {
		if !p.role(d.Pin) || !d.valid() {
			return Book{}, denied
		}
		c.Grants = append(c.Grants, approve(authority, p.group(), d, ""))
	}
	merged, idx, e := mergeRecords(p, c, Changes{})
	if e != nil || len(idx.members) != len(plan.Devices) {
		return Book{}, denied
	}
	return Book{p, merged, map[string]Journal{}}, nil
}
func issue(dir string) error {
	var plan Plan
	if load(filepath.Join(dir, "plan.conf"), &plan) != nil || len(plan.Devices) == 0 {
		return denied
	}
	f := filepath.Join(dir, "approved.conf")
	var old Book
	oldErr := load(f, &old)
	if oldErr != nil && !os.IsNotExist(oldErr) {
		return denied
	}
	k, e := localKey(filepath.Join(dir, "authority.key"), os.IsNotExist(oldErr))
	if e != nil {
		return e
	}
	b, e := certify(k, plan)
	if e != nil {
		return e
	}
	if oldErr == nil {
		if old.Policy.group() != b.Policy.group() {
			return denied
		}
		idx, e := b.Policy.index(b.Changes)
		if e != nil {
			return denied
		}
		for _, g := range old.Grants {
			if !idx.has(g.Member) {
				return denied
			}
		}
	}
	return save(f, b)
}
func execute(dir string, args []string, in io.Reader, out io.Writer) error {
	if len(args) == 1 && args[0] == "issue" {
		return issue(dir)
	}
	var a *Agent
	var e error
	if len(args) == 2 && args[0] == "init" && validName(args[1]) {
		a, e = initialize(dir, args[1])
	} else if len(args) == 1 && (args[0] == "check" || args[0] == "run" || args[0] == "public") {
		a, e = openClient(dir)
	} else {
		return denied
	}
	if e != nil {
		return e
	}
	if args[0] == "run" {
		return a.run(bufio.NewScanner(in), out)
	}
	if e = a.refresh(); e != nil {
		return e
	}
	if args[0] == "public" {
		return json.NewEncoder(out).Encode(a.self)
	}
	if args[0] == "check" {
		rows, e := a.local.saved()
		if e != nil {
			return denied
		}
		if a.joined && a.idx.registrars[a.self.Key] {
			for _, p := range a.book.Policy.Seeds {
				if p != a.self.Pin {
					if _, e := classify(rows, Device{Pin: p}); e != nil {
						return e
					}
				}
			}
		}
	}
	return json.NewEncoder(out).Encode(map[string]any{"ok": true, "version": version, "key": a.self.Key, "joined": a.joined,
		"registrar": a.idx.registrars[a.self.Key], "seeds": len(a.book.Policy.Seeds), "approved": len(a.idx.peers())})
}
func main() {
	dir, e := os.Getwd()
	if e != nil || execute(dir, os.Args[1:], os.Stdin, os.Stdout) != nil {
		fmt.Fprintln(os.Stderr, "Orca Mesh: check local identity, group policy, Orca and Tailscale.")
		os.Exit(1)
	}
}

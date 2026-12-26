package main

import (
	"context"
	"encoding/json"
	"errors"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"time"
)

type Settings struct {
	Name      string `json:"name"`
	Orca      string `json:"orca"`
	Tailscale string `json:"tailscale"`
	Port      int    `json:"port"`
}

const settingsFile = "client.conf"

func locate(name string, extra ...string) string {
	if path, e := exec.LookPath(name); e == nil && filepath.IsAbs(path) {
		extra = append(extra, path)
	}
	for _, p := range extra {
		if filepath.IsAbs(p) {
			if f, e := os.Stat(p); e == nil && !f.IsDir() {
				return p
			}
		}
	}
	return ""
}
func localSettings(name string) (Settings, error) {
	var o, t string
	if runtime.GOOS == "windows" {
		o = locate("orca.exe", os.Getenv("ORCA_CLI_COMMAND"), filepath.Join(os.Getenv("LOCALAPPDATA"), "Programs", "orca", "resources", "bin", "orca.exe"))
		t = locate("tailscale.exe", filepath.Join(os.Getenv("ProgramFiles"), "Tailscale", "tailscale.exe"))
	} else if runtime.GOOS == "darwin" {
		home, _ := os.UserHomeDir()
		o = locate("orca", os.Getenv("ORCA_CLI_COMMAND"), "/Applications/Orca.app/Contents/Resources/bin/orca", filepath.Join(home, "Applications/Orca.app/Contents/Resources/bin/orca"), "/usr/local/bin/orca", "/opt/homebrew/bin/orca")
		t = locate("tailscale", "/Applications/Tailscale.app/Contents/MacOS/Tailscale", "/usr/local/bin/tailscale", "/opt/homebrew/bin/tailscale")
	} else {
		o = locate("orca-ide", os.Getenv("ORCA_CLI_COMMAND"))
		t = locate("tailscale")
	}
	cfg := Settings{name, o, t, port}
	if !cfg.valid() {
		return cfg, denied
	}
	return cfg, nil
}
func (c Settings) valid() bool {
	return validName(c.Name) && filepath.IsAbs(c.Orca) && filepath.IsAbs(c.Tailscale) && c.Port >= 1024 && c.Port <= 65535
}

type Tail struct {
	ID           string
	UserID       int64
	Online       bool
	TailscaleIPs []string
}
type Network struct {
	IP        string
	OwnID     string
	Available map[string]string
}
type Row struct {
	ID                  string
	Name                string
	InstallationID      string
	PreferredEndpointID string
	Endpoints           []struct {
		ID       string
		Endpoint string
	}
}

func endpoint(r Row) string {
	for _, ep := range r.Endpoints {
		if ep.ID != r.PreferredEndpointID && len(r.Endpoints) != 1 {
			continue
		}
		u, e := url.Parse(ep.Endpoint)
		if e == nil && (u.Scheme == "ws" || u.Scheme == "wss") && ipOK(u.Hostname()) && u.User == nil {
			return u.Hostname()
		}
	}
	return ""
}
func classify(rows []Row, d Device) (Row, error) {
	var found *Row
	for j := range rows {
		r := &rows[j]
		if r.InstallationID != d.Installation && !strings.EqualFold(r.Name, d.Name) && endpoint(*r) != d.IP {
			continue
		}
		if found != nil || r.ID == "" || r.InstallationID != d.Installation || endpoint(*r) != d.IP {
			return Row{}, incompatible
		}
		found = r
	}
	if found == nil {
		return Row{}, missing
	}
	return *found, nil
}

type Backend interface {
	network() (Network, error)
	identity() (string, error)
	saved() ([]Row, error)
	verify(Device) error
	offer(string) (string, error)
	add(Device, string) error
}
type Local struct{ Settings }

func runLocal(exe string, args ...string) ([]byte, error) {
	ctx, cancel := context.WithTimeout(context.Background(), 24*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, exe, args...)
	platformCommand(cmd)
	// Use only the desktop user's local CLI. Never inherit a remote route.
	for _, s := range os.Environ() {
		if !strings.HasPrefix(strings.ToUpper(s), "ORCA_") {
			cmd.Env = append(cmd.Env, s)
		}
	}
	out, err := cmd.Output()
	if err != nil || len(out) > 32<<20 {
		return nil, errors.New("local CLI unavailable")
	}
	return out, nil
}
func (l Local) orca(dst any, args ...string) error {
	raw, e := runLocal(l.Orca, append(args, "--json")...)
	if e != nil {
		return e
	}
	var doc struct {
		Ok     bool
		Result json.RawMessage
	}
	if json.Unmarshal(raw, &doc) != nil || !doc.Ok {
		return errors.New("Orca unavailable")
	}
	if dst == nil {
		return nil
	}
	if json.Unmarshal(doc.Result, dst) != nil {
		return denied
	}
	return nil
}
func (l Local) network() (Network, error) {
	var x struct {
		BackendState string
		Self         Tail
		Peer         map[string]Tail
	}
	out, e := runLocal(l.Tailscale, "status", "--json")
	if e != nil || json.Unmarshal(out, &x) != nil || x.BackendState != "Running" || x.Self.UserID == 0 || !idRE.MatchString(x.Self.ID) {
		return Network{}, denied
	}
	n := Network{OwnID: x.Self.ID, Available: make(map[string]string)}
	for _, a := range x.Self.TailscaleIPs {
		if ipOK(a) {
			n.IP = a
			break
		}
	}
	if n.IP == "" || !x.Self.Online {
		return Network{}, denied
	}
	for _, peer := range x.Peer {
		if peer.UserID != x.Self.UserID || !idRE.MatchString(peer.ID) || !peer.Online {
			continue
		}
		for _, ip := range peer.TailscaleIPs {
			if ipOK(ip) && ip != n.IP {
				n.Available[ip] = peer.ID
			}
		}
	}
	return n, nil
}
func (l Local) identity() (string, error) {
	var s struct{ InstallationID string }
	e := l.orca(&s, "worktree", "ps", "--limit", "1")
	if e != nil || !idRE.MatchString(s.InstallationID) {
		return "", denied
	}
	return s.InstallationID, nil
}
func (l Local) saved() ([]Row, error) {
	var s struct{ Environments []Row }
	if e := l.orca(&s, "environment", "list"); e != nil || s.Environments == nil {
		return nil, denied
	}
	return s.Environments, nil
}
func (l Local) verify(d Device) error {
	rows, e := l.saved()
	if e != nil {
		return e
	}
	row, e := classify(rows, d)
	if e != nil {
		return e
	}
	var status struct {
		Runtime struct {
			Reachable       bool
			ConnectionState string
			RuntimeID       string
		}
	}
	if l.orca(&status, "status", "--environment", row.ID) != nil || !status.Runtime.Reachable || status.Runtime.ConnectionState != "connected" || status.Runtime.RuntimeID == "" {
		return denied
	}
	var w struct{ InstallationID string }
	if l.orca(&w, "worktree", "ps", "--limit", "1", "--environment", row.ID) != nil || w.InstallationID != d.Installation {
		return denied
	}
	return nil
}
func (l Local) offer(ip string) (string, error) {
	var pair struct{ PairingURL string }
	if !ipOK(ip) || l.orca(&pair, "pair", "--address", ip) != nil || !offerFor(pair.PairingURL, ip, "") {
		return "", denied
	}
	return pair.PairingURL, nil
}
func offerFor(s, ip, installation string) bool {
	const prefix = "orca://pair?code="
	if !ipOK(ip) || !strings.HasPrefix(s, prefix) || len(s) > 12000 {
		return false
	}
	code := strings.TrimPrefix(s, prefix)
	raw, e := enc.DecodeString(code)
	if e != nil || enc.EncodeToString(raw) != code {
		return false
	}
	var x struct {
		V                                                          int
		Endpoint, Scope, PublicKeyB64, DeviceToken, PairedDeviceID string
		Relay                                                      json.RawMessage
		HostDescriptor                                             *struct{ InstallationID, MachineBinding string }
	}
	if strictly(raw, &x) != nil || x.V != 2 || x.DeviceToken == "" || x.PublicKeyB64 == "" || len(x.Relay) != 0 || (x.Scope != "" && x.Scope != "runtime") {
		return false
	}
	if x.HostDescriptor != nil && installation != "" && x.HostDescriptor.InstallationID != installation {
		return false
	}
	u, e := url.Parse(x.Endpoint)
	return e == nil && u.User == nil && (u.Scheme == "ws" || u.Scheme == "wss") && u.Hostname() == ip && u.Port() != "" && u.RawQuery == "" && u.Fragment == ""
}
func (l Local) add(d Device, link string) error {
	if !offerFor(link, d.IP, d.Installation) || !d.valid() {
		return denied
	}
	rows, e := l.saved()
	if e != nil {
		return e
	}
	if _, e = classify(rows, d); e != missing {
		return e
	}
	// The Orca CLI accepts an offer only as an argument. Never log that argv.
	return l.orca(nil, "environment", "add", "--name", d.Name, "--pairing-code", link)
}

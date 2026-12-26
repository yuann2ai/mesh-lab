// MeshCore is the local, user-session companion. It has no remote shell API.
package main

import (
	"bytes"
	"crypto/ed25519"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/netip"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
)

const version = 2
const port = 47835
const maxNodes = 128
const stateFile = "mesh.conf"
const identityFile = "identity.key"

var (
	nameRE       = regexp.MustCompile("^[a-z0-9][a-z0-9_-]{0,47}$")
	idRE         = regexp.MustCompile("^[a-zA-Z0-9_.:-]{1,180}$")
	tagRE        = regexp.MustCompile("^[a-f0-9]{64}$")
	tailRange    = netip.MustParsePrefix("100.64.0.0/10")
	denied       = errors.New("verification refused")
	incompatible = errors.New("identity conflict")
	missing      = errors.New("not enrolled")
	enc          = base64.RawURLEncoding
)

func ipOK(s string) bool {
	addr, err := netip.ParseAddr(s)
	return err == nil && addr.Is4() && tailRange.Contains(addr) && addr.String() == s
}
func validName(s string) bool           { return nameRE.MatchString(s) && s != "local" && s != "root" }
func hash(data []byte) string           { d := sha256.Sum256(data); return hex.EncodeToString(d[:]) }
func keyOf(k ed25519.PrivateKey) string { return enc.EncodeToString(k.Public().(ed25519.PublicKey)) }
func public(s string) ed25519.PublicKey {
	b, e := enc.DecodeString(s)
	if e != nil || len(b) != ed25519.PublicKeySize || enc.EncodeToString(b) != s {
		return nil
	}
	return ed25519.PublicKey(b)
}
func strictly(b []byte, v any) error {
	d := json.NewDecoder(bytes.NewReader(b))
	d.DisallowUnknownFields()
	if e := d.Decode(v); e != nil {
		return e
	}
	if d.Decode(new(any)) != io.EOF {
		return denied
	}
	return nil
}
func message(v any) []byte {
	b, err := json.Marshal(v)
	if err != nil {
		panic("non-serializable protocol value")
	}
	return b
}
func sign(k ed25519.PrivateKey, doc []byte) string { return enc.EncodeToString(ed25519.Sign(k, doc)) }
func validSignature(key string, doc []byte, sig string) bool {
	k := public(key)
	b, err := enc.DecodeString(sig)
	return err == nil && k != nil && enc.EncodeToString(b) == sig && ed25519.Verify(k, doc, b)
}

type Pin struct {
	Name         string `json:"name"`
	IP           string `json:"ip"`
	Installation string `json:"installation"`
	TailID       string `json:"tailnet_id"`
}

func (p Pin) valid() bool {
	return validName(p.Name) && ipOK(p.IP) && idRE.MatchString(p.Installation) && idRE.MatchString(p.TailID)
}
func (p Pin) overlaps(b Pin) bool {
	return p.Name == b.Name || p.IP == b.IP || p.Installation == b.Installation || p.TailID == b.TailID
}

type Device struct {
	Pin
	Key string `json:"key"`
}

func (d Device) valid() bool            { return d.Pin.valid() && public(d.Key) != nil }
func (d Device) collides(b Device) bool { return d.Key == b.Key || d.Pin.overlaps(b.Pin) }

// Each installation owns its key. Only the owner's offline deployment utility
// can certify a registrar, and only for a pin in the fixed group policy.
type Policy struct {
	Version int      `json:"version"`
	Root    string   `json:"authority"`
	Primary string   `json:"primary"`
	Seeds   []Pin    `json:"registrars"`
	Deny    []string `json:"excluded_fingerprints,omitempty"`
}

func (p Policy) group() string { return hash(message(p)) }
func (p Policy) excluded(tailID string) bool {
	h := hash([]byte(tailID))
	for _, e := range p.Deny {
		if e == h {
			return true
		}
	}
	return false
}
func (p Policy) role(pin Pin) bool {
	for _, s := range p.Seeds {
		if pin == s {
			return true
		}
	}
	return false
}
func (p Policy) ok() bool {
	if p.Version != version || len(p.Seeds) == 0 || len(p.Seeds) > maxNodes || public(p.Root) == nil || len(p.Deny) > maxNodes {
		return false
	}
	main := false
	for _, ex := range p.Deny {
		if !tagRE.MatchString(ex) {
			return false
		}
	}
	for i, s := range p.Seeds {
		if !s.valid() || p.excluded(s.TailID) {
			return false
		}
		if s.Name == p.Primary {
			main = true
		}
		for _, b := range p.Seeds[:i] {
			if b.overlaps(s) {
				return false
			}
		}
	}
	return main
}

type Grant struct {
	Member    Device `json:"member"`
	Issuer    string `json:"issuer"`
	Consent   string `json:"consent,omitempty"`
	Signature string `json:"signature"`
}
type Block struct {
	Target    Device `json:"target"`
	Issuer    string `json:"issuer"`
	Signature string `json:"signature"`
}

func proof(group, action, issuer string, d Device) []byte {
	return message(struct {
		Protocol, Group, Action, Signer string
		Subject                         Device
	}{"Orca Mesh 2", group, action, issuer, d})
}
func consentPayload(g string, d Device) []byte {
	return proof(g, "consent-to-mutual-orca-access", d.Key, d)
}
func approve(k ed25519.PrivateKey, group string, d Device, consent string) Grant {
	return Grant{d, keyOf(k), consent, sign(k, proof(group, "admit", keyOf(k), d))}
}
func block(k ed25519.PrivateKey, group string, d Device) Block {
	return Block{d, keyOf(k), sign(k, proof(group, "block", keyOf(k), d))}
}

// The immutable policy and signed changes may travel between peers. The
// direction journal, private identity, paths and pairing data never travel.
type Changes struct {
	Grants []Grant `json:"grants,omitempty"`
	Blocks []Block `json:"blocks,omitempty"`
}
type Journal struct {
	Checked      bool `json:"checked_outbound,omitempty"`
	Acknowledged bool `json:"acknowledged_inbound,omitempty"`
	Confirmed    bool `json:"peer_received_ack,omitempty"`
}
type Book struct {
	Policy Policy `json:"policy"`
	Changes
	Links map[string]Journal `json:"directions"`
}
type Index struct {
	members    map[string]Device
	registrars map[string]bool
	banned     []Device
}

func (i Index) blocked(d Device) bool {
	for _, b := range i.banned {
		if b.Key == d.Key || b.TailID == d.TailID || b.Installation == d.Installation {
			return true
		}
	}
	return false
}
func (i Index) has(d Device) bool { return d.Key != "" && i.members[d.Key] == d && !i.blocked(d) }
func (i Index) peers() []Device {
	var v []Device
	for _, d := range i.members {
		if i.has(d) {
			v = append(v, d)
		}
	}
	sort.Slice(v, func(a, b int) bool { return v[a].Name < v[b].Name })
	return v
}
func (p Policy) admissible(d Device) bool {
	if !d.valid() || d.Key == p.Root || p.excluded(d.TailID) {
		return false
	}
	for _, seed := range p.Seeds {
		if d.Pin.overlaps(seed) && d.Pin != seed {
			return false
		}
	}
	return true
}
func (p Policy) index(c Changes) (Index, error) {
	idx := Index{members: make(map[string]Device), registrars: make(map[string]bool)}
	if !p.ok() || len(c.Grants) > 2*maxNodes || len(c.Blocks) > 2*maxNodes {
		return idx, denied
	}
	g := p.group()
	for _, a := range c.Grants {
		d := a.Member
		if !p.admissible(d) || !validSignature(a.Issuer, proof(g, "admit", a.Issuer, d), a.Signature) {
			return idx, denied
		}
		if p.role(d.Pin) {
			if a.Issuer != p.Root || a.Consent != "" {
				return idx, denied
			}
			idx.registrars[d.Key] = true
		}
		if old, ok := idx.members[d.Key]; ok && old != d {
			return idx, incompatible
		}
		idx.members[d.Key] = d
	}
	if len(idx.members) > maxNodes {
		return idx, denied
	}
	for _, a := range c.Grants {
		d := a.Member
		if !p.role(d.Pin) && (!idx.registrars[a.Issuer] || !validSignature(d.Key, consentPayload(g, d), a.Consent)) {
			return idx, denied
		}
	}
	for _, b := range c.Blocks {
		if !idx.registrars[b.Issuer] || !p.admissible(b.Target) || p.role(b.Target.Pin) ||
			!validSignature(b.Issuer, proof(g, "block", b.Issuer, b.Target), b.Signature) {
			return idx, denied
		}
		for _, s := range p.Seeds {
			if s.overlaps(b.Target.Pin) {
				return idx, denied
			}
		}
		if idx.registrars[b.Target.Key] {
			return idx, denied
		}
		idx.banned = append(idx.banned, b.Target)
	}
	// Fail closed if distinct approved devices reuse an identifier.
	connected := idx.peers()
	for i, d := range connected {
		for _, b := range connected[:i] {
			if d.collides(b) {
				return idx, incompatible
			}
		}
	}
	return idx, nil
}
func mergeRecords(p Policy, a, b Changes) (Changes, Index, error) {
	all := Changes{}
	gs, bs := map[string]Grant{}, map[string]Block{}
	for _, in := range []Changes{a, b} {
		for _, g := range in.Grants {
			gs[hash(message(g))] = g
		}
		for _, v := range in.Blocks {
			bs[hash(message(v))] = v
		}
	}
	for _, v := range gs {
		all.Grants = append(all.Grants, v)
	}
	for _, v := range bs {
		all.Blocks = append(all.Blocks, v)
	}
	idx, err := p.index(all)
	if err != nil {
		return Changes{}, Index{}, err
	}
	sort.Slice(all.Grants, func(i, j int) bool { return all.Grants[i].Signature < all.Grants[j].Signature })
	sort.Slice(all.Blocks, func(i, j int) bool { return all.Blocks[i].Signature < all.Blocks[j].Signature })
	return all, idx, nil
}
func save(path string, obj any) error {
	raw, e := json.MarshalIndent(obj, "", "  ")
	if e != nil {
		return e
	}
	tmp, e := os.CreateTemp(filepath.Dir(path), ".mesh-*.tmp")
	if e != nil {
		return e
	}
	defer os.Remove(tmp.Name())
	if _, e = tmp.Write(append(raw, '\n')); e == nil {
		e = tmp.Sync()
	}
	if c := tmp.Close(); e == nil {
		e = c
	}
	if e != nil {
		return e
	}
	return os.Rename(tmp.Name(), path)
}
func load(path string, out any) error {
	b, e := os.ReadFile(path)
	if e != nil {
		return e
	}
	if len(b) > 2<<20 {
		return denied
	}
	return strictly(b, out)
}
func localKey(path string, create bool) (ed25519.PrivateKey, error) {
	if create {
		_, key, e := ed25519.GenerateKey(rand.Reader)
		if e != nil {
			return nil, e
		}
		f, e := os.OpenFile(path, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
		if e == nil {
			_, w := fmt.Fprintln(f, enc.EncodeToString(key.Seed()))
			if c := f.Close(); w == nil {
				w = c
			}
			return key, w
		}
		if !os.IsExist(e) {
			return nil, e
		}
	}
	stat, e := os.Lstat(path)
	if e != nil || !stat.Mode().IsRegular() {
		return nil, denied
	}
	body, e := os.ReadFile(path)
	if e != nil {
		return nil, e
	}
	seed, e := enc.DecodeString(strings.TrimSpace(string(body)))
	if e != nil || len(seed) != ed25519.SeedSize {
		return nil, denied
	}
	return ed25519.NewKeyFromSeed(seed), nil
}

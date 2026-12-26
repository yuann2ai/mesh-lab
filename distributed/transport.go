package main

import (
	"crypto/ed25519"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/binary"
	"io"
	"math/big"
	"net"
	"strconv"
	"time"
)

// Each connection carries one request and one reply. Only the selected
// devices can participate. There is no file, command or shell transport.
type Packet struct {
	Op     string        `json:"op"`
	From   Device        `json:"from"`
	Group  string        `json:"group,omitempty"`
	Update *Changes      `json:"update,omitempty"`
	Intro  *Introduction `json:"intro,omitempty"`
	Link   string        `json:"link,omitempty"`
}

const maxFrame = 768 * 1024

func frame(w io.Writer, b []byte) error {
	if len(b) == 0 || len(b) > maxFrame {
		return denied
	}
	if e := binary.Write(w, binary.BigEndian, uint32(len(b))); e != nil {
		return e
	}
	_, e := w.Write(b)
	return e
}
func unframe(r io.Reader, limit uint32) ([]byte, error) {
	var n uint32
	if binary.Read(r, binary.BigEndian, &n) != nil || n == 0 || n > limit {
		return nil, denied
	}
	body := make([]byte, n)
	_, e := io.ReadFull(r, body)
	return body, e
}
func certificate(key ed25519.PrivateKey, ip string) (tls.Certificate, error) {
	id, e := rand.Int(rand.Reader, new(big.Int).Lsh(big.NewInt(1), 126))
	if e != nil || !ipOK(ip) {
		return tls.Certificate{}, denied
	}
	id.Add(id, big.NewInt(1))
	now := time.Now()
	tmpl := &x509.Certificate{
		SerialNumber: id, Subject: pkix.Name{CommonName: "Orca Mesh peer"},
		NotBefore: now.Add(-10 * time.Minute), NotAfter: now.AddDate(1, 0, 0),
		IPAddresses: []net.IP{net.ParseIP(ip)}, KeyUsage: x509.KeyUsageDigitalSignature,
		ExtKeyUsage: []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth, x509.ExtKeyUsageClientAuth},
	}
	der, e := x509.CreateCertificate(rand.Reader, tmpl, tmpl, key.Public(), key)
	if e != nil {
		return tls.Certificate{}, e
	}
	leaf, e := x509.ParseCertificate(der)
	return tls.Certificate{Certificate: [][]byte{der}, PrivateKey: key, Leaf: leaf}, e
}
func certKey(cert *x509.Certificate, ip, key string) (string, error) {
	pub, ok := cert.PublicKey.(ed25519.PublicKey)
	if !ok || !ipOK(ip) || cert.VerifyHostname(ip) != nil || time.Now().Before(cert.NotBefore) || time.Now().After(cert.NotAfter) {
		return "", denied
	}
	got := enc.EncodeToString(pub)
	if key != "" && key != got {
		return "", denied
	}
	return got, nil
}
func secure(raw net.Conn, own tls.Certificate, ip, key string, server bool) (*tls.Conn, string, error) {
	raw.SetDeadline(time.Now().Add(7 * time.Second))
	cfg := &tls.Config{MinVersion: tls.VersionTLS13, Certificates: []tls.Certificate{own}, SessionTicketsDisabled: true, NextProtos: []string{"orca-mesh/2"}}
	var conn *tls.Conn
	if server {
		// Only the public certificate is sent before TLS. Client certificate
		// possession is checked by TLS. Membership is verified separately.
		if frame(raw, own.Certificate[0]) != nil {
			return nil, "", denied
		}
		cfg.ClientAuth = tls.RequireAnyClientCert
		conn = tls.Server(raw, cfg)
	} else {
		der, e := unframe(raw, 4096)
		if e != nil {
			return nil, "", denied
		}
		leaf, e := x509.ParseCertificate(der)
		if e != nil {
			return nil, "", denied
		}
		if _, e = certKey(leaf, ip, key); e != nil {
			return nil, "", denied
		}
		cfg.RootCAs = x509.NewCertPool()
		cfg.RootCAs.AddCert(leaf)
		cfg.ServerName = ip
		conn = tls.Client(raw, cfg)
	}
	if conn.Handshake() != nil {
		return nil, "", denied
	}
	st := conn.ConnectionState()
	if len(st.PeerCertificates) != 1 || st.NegotiatedProtocol != "orca-mesh/2" {
		return nil, "", denied
	}
	who, e := certKey(st.PeerCertificates[0], ip, key)
	conn.SetDeadline(time.Now().Add(35 * time.Second))
	return conn, who, e
}
func readPacket(r io.Reader, ip, tail, key string) (Packet, error) {
	var p Packet
	b, e := unframe(r, maxFrame)
	if e != nil || strictly(b, &p) != nil || !p.From.valid() || p.From.IP != ip || p.From.TailID != tail || p.From.Key != key {
		return Packet{}, denied
	}
	return p, nil
}

type exchangeFunc func(tls.Certificate, string, string, string, Packet) (Packet, error)

func exchange(conn net.Conn, cert tls.Certificate, ip, tail, key string, p Packet) (Packet, error) {
	defer conn.Close()
	c, remote, e := secure(conn, cert, ip, key, false)
	if e != nil || frame(c, message(p)) != nil {
		return Packet{}, denied
	}
	reply, e := readPacket(c, ip, tail, remote)
	if e != nil || reply.Op != p.Op || reply.Group != p.Group {
		return Packet{}, denied
	}
	return reply, nil
}
func address(ip string, port int) string { return net.JoinHostPort(ip, strconv.Itoa(port)) }
func tcp(port int) exchangeFunc {
	return func(cert tls.Certificate, ip, tail, key string, p Packet) (Packet, error) {
		if !ipOK(ip) || !ipOK(p.From.IP) {
			return Packet{}, denied
		}
		d := net.Dialer{LocalAddr: &net.TCPAddr{IP: net.ParseIP(p.From.IP)}, Timeout: 3 * time.Second}
		raw, e := d.Dial("tcp4", address(ip, port))
		if e != nil {
			return Packet{}, denied
		}
		return exchange(raw, cert, ip, tail, key, p)
	}
}
func (a *Agent) serve(raw net.Conn, ip string) {
	defer raw.Close()
	a.mu.Lock()
	tail, cert, ok := a.destination(ip)
	a.mu.Unlock()
	if !ok {
		return
	}
	c, key, e := secure(raw, cert, ip, "", true)
	if e != nil {
		return
	}
	p, e := readPacket(c, ip, tail, key)
	if e != nil {
		return
	}
	out, e := a.receive(p)
	if e != nil {
		return
	}
	frame(c, message(out))
}

package hub

// Every answer the launcher must not believe, every request it cannot build and every failure of the transport is an
// error of the one call, never a result.

import (
	"bytes"
	"context"
	"crypto/ed25519"
	"crypto/sha256"
	"crypto/x509"
	"encoding/base64"
	"encoding/hex"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

// answer is how the double answers one request.
type answer struct {
	status  int
	body    string
	keyID   string
	hubTime string
	sig     string
	signer  ed25519.PrivateKey
	length  string
}

type answering struct {
	hubKey ed25519.PrivateKey
	next   answer
}

func (a *answering) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	next := a.next
	body := []byte(next.body)
	hubTime := next.hubTime
	if hubTime == "" {
		hubTime = time.Now().UTC().Format("2006-01-02T15:04:05Z")
	}
	signer := next.signer
	if signer == nil {
		signer = a.hubKey
	}
	sum := sha256.Sum256(body)
	text := ResponseText(r.Header.Get("Agent-Key"), r.Header.Get("Agent-Nonce"), r.Header.Get("Agent-Time"), next.status,
		hubTime, hex.EncodeToString(sum[:]))
	sig := next.sig
	if sig == "" {
		sig = base64.RawURLEncoding.EncodeToString(ed25519.Sign(signer, text))
	}
	keyID := next.keyID
	if keyID == "" {
		keyID = "hub-test-1"
	}
	w.Header().Set("Agent-Hub-Key", keyID)
	w.Header().Set("Agent-Hub-Time", hubTime)
	w.Header().Set("Agent-Hub-Signature", sig)
	if next.length != "" {
		w.Header().Set("Content-Length", next.length)
	}
	w.WriteHeader(next.status)
	w.Write(body)
}

func answeringClient(t *testing.T) (*Client, *answering, *httptest.Server) {
	t.Helper()
	_, device, _ := ed25519.GenerateKey(nil)
	hubPublic, hubKey, _ := ed25519.GenerateKey(nil)
	double := &answering{hubKey: hubKey}
	server := httptest.NewTLSServer(double)
	t.Cleanup(server.Close)
	roots := x509.NewCertPool()
	roots.AddCert(server.Certificate())
	client, err := New(server.URL, "device.0193002d000070008000000000000001", device, hubPublic, roots)
	if err != nil {
		t.Fatal(err)
	}
	return client, double, server
}

func TestAnAnswerTheLauncherMustNotBelieveIsAnError(t *testing.T) {
	client, double, _ := answeringClient(t)
	_, stranger, _ := ed25519.GenerateKey(nil)
	cases := []struct {
		name string
		next answer
	}{
		{"a bad hub key ID", answer{status: 200, body: `{}`, keyID: "Hub Key!"}},
		{"a bad hub time", answer{status: 200, body: `{}`, hubTime: "yesterday"}},
		{"a signature that is no b64u of 64 bytes", answer{status: 200, body: `{}`, sig: "AAAA"}},
		{"a signature of another key", answer{status: 200, body: `{}`, signer: stranger}},
		{"a time outside the window", answer{status: 200, body: `{}`, hubTime: "2000-01-01T00:00:00Z"}},
		{"an answer too large", answer{status: 200, body: strings.Repeat("x", MaxAnswer+1)}},
		{"a status that is neither success nor refusal", answer{status: 304, body: ``}},
		{"a body that is no JSON", answer{status: 200, body: `not json`}},
	}
	for _, c := range cases {
		double.next = c.next
		var into map[string]any
		if err := client.Call(context.Background(), "GET", "/v1/device/launcher/orders", nil, &into); err == nil {
			t.Errorf("%s was believed", c.name)
		}
	}
	double.next = answer{status: 403, body: `{"error":"Not A Code"}`}
	var refusal *Refusal
	err := client.Call(context.Background(), "GET", "/v1/device/launcher/orders", nil, nil)
	if !errors.As(err, &refusal) || refusal.Code != "unknown" || refusal.Error() != "hub refused: 403 unknown" {
		t.Fatalf("%v", err)
	}
}

// A signed 404 names its code only with the hub's one error body: `error` with a code and at most `detail` with an
// object, each once, in that case, and nothing after it. Any other body is the code `unknown`, so no such refusal is
// taken for the final not_found of a result.
func TestARefusalNamesItsCodeOnlyWithTheHubsErrorBody(t *testing.T) {
	client, double, _ := answeringClient(t)
	for _, c := range []struct{ body, want string }{
		{`{"error":"not_found"}`, "not_found"},
		{`{"error":"not_found","detail":{"order":"x"}}`, "not_found"},
		{` {"detail":{},"error":"not_found"} `, "not_found"},
		{`{"error":"not_found","extra":1}`, "unknown"},
		{`{"Error":"not_found"}`, "unknown"},
		{`{"ERROR":"not_found"}`, "unknown"},
		{`{"error":"not_found","error":"not_found"}`, "unknown"},
		{`{"error":"not_found"}{}`, "unknown"},
		{`{"error":"not_found"} x`, "unknown"},
		{`{"error":"not_found","detail":"x"}`, "unknown"},
		{`{"error":"not_found","detail":{},"detail":{}}`, "unknown"},
		{`{"error":null}`, "unknown"},
		{`{"error":1}`, "unknown"},
		{`["not_found"]`, "unknown"},
		{`{}`, "unknown"},
		{``, "unknown"},
		{`{"error":"not_found"`, "unknown"},
		{`{"error":"not_found","detail":{"a":1},"x":null}`, "unknown"},
	} {
		double.next = answer{status: 404, body: c.body}
		err := client.Call(context.Background(), "POST", "/v1/device/launcher/orders/x/result", map[string]any{}, nil)
		var refusal *Refusal
		if !errors.As(err, &refusal) || refusal.Status != 404 || refusal.Code != c.want {
			t.Errorf("%q gave %v, want the code %s", c.body, err, c.want)
		}
	}
}

// Fields reads exactly one object of the listed names, each once and in their case, with nothing after it.
func TestFieldsTakeOnlyTheExactShape(t *testing.T) {
	if fields, ok := Fields([]byte(`{"state":"done"}`), "state"); !ok || string(fields["state"]) != `"done"` {
		t.Fatalf("%v %v", fields, ok)
	}
	if fields, ok := Fields([]byte(`{}`), "state"); !ok || len(fields) != 0 {
		t.Fatalf("an empty object gave %v %v", fields, ok)
	}
	for _, body := range []string{`{"state":"done","other":1}`, `{"State":"done"}`, `{"state":"done","state":"done"}`,
		`{"state":"done"} {}`, `{"state":"done"}]`, `"done"`, `null`, ``, `{"state":}`} {
		if _, ok := Fields([]byte(body), "state"); ok {
			t.Errorf("%q was taken", body)
		}
	}
}

func TestARequestThatCannotBeBuiltOrSentIsAnError(t *testing.T) {
	client, double, server := answeringClient(t)
	double.next = answer{status: 200, body: `{}`}
	if err := client.Call(context.Background(), "POST", "/v1/x", make(chan int), nil); err == nil {
		t.Fatal("a body that is no JSON was sent")
	}
	if err := client.Call(context.Background(), "GET", "relative", nil, nil); err == nil {
		t.Fatal("a relative target was sent")
	}
	if err := client.Call(context.Background(), "BAD METHOD", "/v1/x", nil, nil); err == nil {
		t.Fatal("a bad method was sent")
	}
	server.Close()
	if err := client.Call(context.Background(), "GET", "/v1/x", nil, nil); err == nil {
		t.Fatal("a closed hub answered")
	}
	if _, err := New("ftp://hub.example", "device.x", nil, nil, nil); err == nil {
		t.Fatal("a client of a bad hub URL")
	}
	if _, err := Roots([]byte("no certificate")); err == nil {
		t.Fatal("roots without a certificate")
	}
}

func TestAnImageFetchThatCannotBeBuiltOrIsCutIsAnError(t *testing.T) {
	client, double, server := answeringClient(t)
	var out bytes.Buffer
	for _, address := range []string{"https://%zz", "https://x/#fragment", "https://[::1"} {
		if _, err := client.Fetch(context.Background(), address, &out, 10, time.Second); err == nil {
			t.Errorf("%s was fetched", address)
		}
	}
	// an address without a path asks for /
	double.next = answer{status: 200, body: "0123"}
	if n, err := client.Fetch(context.Background(), server.URL, &out, 10, time.Second); err != nil || n != 4 {
		t.Fatalf("%d %v", n, err)
	}
	// fewer bytes than the answer announced: the transfer breaks off
	double.next = answer{status: 200, body: "0123", length: "100"}
	if _, err := client.Fetch(context.Background(), server.URL+"/x", &out, 1000, time.Second); err == nil {
		t.Fatal("a cut image was taken")
	}
	server.Close()
	if _, err := client.Fetch(context.Background(), server.URL+"/x", &out, 10, time.Second); err == nil {
		t.Fatal("a closed executor answered")
	}
}

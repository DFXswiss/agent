package hub

// Section 4 and L4 (ADR-2020): every request is signed like a device request, every answer must carry the pinned hub
// key's signature, and every request has a deadline.

import (
	"bytes"
	"context"
	"crypto/ed25519"
	"crypto/sha256"
	"crypto/x509"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

type hubDouble struct {
	devicePublic ed25519.PublicKey
	hubKey       ed25519.PrivateKey
	sign         bool
	delay        time.Duration
	status       int
	body         string
	retry        string // the Retry-After of the answer ("" for none)
	location     string // the Location of the answer ("" for none)
	seen         *http.Request
	targeted     atomic.Int32 // the requests of /target, a real target of a redirect that would answer 200
}

func (h *hubDouble) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	if r.URL.Path == "/target" {
		h.targeted.Add(1)
		w.WriteHeader(http.StatusOK)
		w.Write([]byte(`{"open_orders":1}`))
		return
	}
	h.seen = r
	body, _ := io.ReadAll(r.Body)
	sum := sha256.Sum256(body)
	host := strings.TrimPrefix(strings.TrimPrefix(r.Host, "http://"), "")
	text := RequestText(r.Header.Get("Agent-Key"), r.Method, host, r.URL.RequestURI(), r.Header.Get("Agent-Time"),
		r.Header.Get("Agent-Nonce"), hex.EncodeToString(sum[:]))
	sig, _ := base64.RawURLEncoding.DecodeString(r.Header.Get("Agent-Signature"))
	if !ed25519.Verify(h.devicePublic, text, sig) {
		w.WriteHeader(401)
		return
	}
	time.Sleep(h.delay)
	answer := []byte(h.body)
	if h.sign {
		hubTime := time.Now().UTC().Format("2006-01-02T15:04:05Z")
		answerSum := sha256.Sum256(answer)
		signed := ResponseText(r.Header.Get("Agent-Key"), r.Header.Get("Agent-Nonce"), r.Header.Get("Agent-Time"),
			h.status, hubTime, hex.EncodeToString(answerSum[:]))
		w.Header().Set("Agent-Hub-Key", "hub-test-1")
		w.Header().Set("Agent-Hub-Time", hubTime)
		w.Header().Set("Agent-Hub-Signature", base64.RawURLEncoding.EncodeToString(ed25519.Sign(h.hubKey, signed)))
	}
	if h.retry != "" {
		w.Header().Set("Retry-After", h.retry)
	}
	if h.location != "" {
		w.Header().Set("Location", h.location)
	}
	w.WriteHeader(h.status)
	w.Write(answer)
}

// setup serves h over TLS; the client trusts only the test server's certificate (as ca_file pins the hub's roots).
func setup(t *testing.T, h *hubDouble) *Client {
	t.Helper()
	client, _ := setupServer(t, h)
	return client
}

func setupServer(t *testing.T, h *hubDouble) (*Client, *httptest.Server) {
	t.Helper()
	devicePublic, device, _ := ed25519.GenerateKey(nil)
	hubPublic, hub, _ := ed25519.GenerateKey(nil)
	h.devicePublic, h.hubKey = devicePublic, hub
	server := httptest.NewTLSServer(h)
	t.Cleanup(server.Close)
	roots := x509.NewCertPool()
	roots.AddCert(server.Certificate())
	client, err := New(server.URL, "device.0193002d000070008000000000000001", device, hubPublic, roots)
	if err != nil {
		t.Fatal(err)
	}
	return client, server
}

func TestASignedRequestGetsTheVerifiedAnswer(t *testing.T) {
	h := &hubDouble{sign: true, status: 200, body: `{"open_orders":2}`}
	client := setup(t, h)
	var answer struct {
		OpenOrders int `json:"open_orders"`
	}
	if err := client.Call(context.Background(), "POST", "/v1/device/launcher/report", map[string]int{"a": 1}, &answer); err != nil {
		t.Fatal(err)
	}
	if answer.OpenOrders != 2 || h.seen.Header.Get("Content-Type") != "application/json" {
		t.Fatalf("answer %+v", answer)
	}
}

func TestAnUnsignedAnswerIsRefusedAndASignedRefusalNamesItsCode(t *testing.T) {
	h := &hubDouble{sign: false, status: 200, body: `{}`}
	client := setup(t, h)
	if err := client.Call(context.Background(), "GET", "/v1/device/launcher/orders", nil, nil); !errors.Is(err, ErrUnsigned) {
		t.Fatalf("an unsigned answer gave %v", err)
	}
	h.sign, h.status, h.body = true, 404, `{"error":"not_found"}`
	err := client.Call(context.Background(), "POST", "/v1/device/launcher/orders/x/result", map[string]any{}, nil)
	var refusal *Refusal
	if !errors.As(err, &refusal) || refusal.Code != "not_found" || !refusal.Refused() {
		t.Fatalf("a refusal gave %v", err)
	}
	h.status = 503
	err = client.Call(context.Background(), "GET", "/v1/device/launcher/orders", nil, nil)
	if !errors.As(err, &refusal) || refusal.Refused() {
		t.Fatalf("a 503 must stay repeatable: %v", err)
	}
}

// A 429 of the hub (rate_limited) took nothing: it is no refusal for good, and its Retry-After is the pause the
// launcher keeps, read like the runner's client reads it (whole seconds, 1 s to RetryAfterMax).
func TestARateLimitIsNoRefusalForGoodAndNamesItsPause(t *testing.T) {
	h := &hubDouble{sign: true, status: 429, body: `{"error":"rate_limited"}`, retry: "7"}
	client := setup(t, h)
	err := client.Call(context.Background(), "POST", "/v1/device/launcher/orders/x/result", map[string]any{}, nil)
	var refusal *Refusal
	if !errors.As(err, &refusal) || refusal.Refused() || refusal.RetryAfter != 7*time.Second {
		t.Fatalf("a 429 gave %v (%+v)", err, refusal)
	}
	for value, want := range map[string]time.Duration{
		"": 0, "0": time.Second, "3600": RetryAfterMax, "86400": RetryAfterMax, "99999999999999999999": RetryAfterMax,
		"1.5": 0, "-1": 0, "Wed, 21 Oct 2026 07:28:00 GMT": 0,
	} {
		header := http.Header{}
		if value != "" {
			header.Set("Retry-After", value)
		}
		if got := retryAfter(header); got != want {
			t.Errorf("Retry-After %q: %v, want %v", value, got, want)
		}
	}
	h.status, h.body, h.retry = 503, `{"error":"unavailable"}`, "1"
	err = client.Call(context.Background(), "POST", "/v1/device/launcher/report", map[string]any{}, nil)
	if !errors.As(err, &refusal) || refusal.Refused() || refusal.RetryAfter != time.Second {
		t.Fatalf("a 503 gave %v (%+v)", err, refusal)
	}
}

func TestEveryCallHasADeadline(t *testing.T) {
	h := &hubDouble{sign: true, status: 200, body: `{}`, delay: 3 * time.Second}
	client, server := setupServer(t, h)
	ctx, cancel := context.WithTimeout(context.Background(), 500*time.Millisecond)
	defer cancel()
	start := time.Now()
	if err := client.Call(ctx, "GET", "/v1/device/launcher/orders", nil, nil); err == nil {
		t.Fatal("a stalled hub answered")
	}
	if time.Since(start) > 2*time.Second {
		t.Fatalf("the call took %v", time.Since(start))
	}
	var out bytes.Buffer
	if _, err := client.Fetch(context.Background(), server.URL+"/archive/v1/images/x", &out, 10, 300*time.Millisecond); err == nil {
		t.Fatal("a stalled image fetch ended without its deadline")
	}
}

// The image is fetched from the order's address with a request signed for that address's host (the double checks
// the signature over its own host line), bounded by the size of the order.
func TestAnImageIsFetchedFromItsAddressBoundedByItsSize(t *testing.T) {
	h := &hubDouble{status: 200, body: "0123456789abc"}
	client, server := setupServer(t, h)
	address := server.URL + "/archive/v1/images/" + strings.Repeat("ab", 32) + "?part=1"
	var out bytes.Buffer
	if _, err := client.Fetch(context.Background(), address, &out, 10, time.Minute); err == nil {
		t.Fatal("an image larger than its order was taken")
	}
	h.body = "0123456789"
	out.Reset()
	if n, err := client.Fetch(context.Background(), address, &out, 10, time.Minute); err != nil || n != 10 {
		t.Fatalf("%d %v", n, err)
	}
	if h.seen.URL.RequestURI() != "/archive/v1/images/"+strings.Repeat("ab", 32)+"?part=1" {
		t.Fatalf("fetched %s", h.seen.URL.RequestURI())
	}
}

func TestAnImageAddressMustBeHTTPSAndARedirectIsNotFollowed(t *testing.T) {
	h := &hubDouble{status: 302, body: ""}
	client, server := setupServer(t, h)
	var out bytes.Buffer
	for _, address := range []string{"http://127.0.0.1:1/x", "https://user@127.0.0.1/x", "ftp://x/y", "https:///x"} {
		if _, err := client.Fetch(context.Background(), address, &out, 10, time.Second); err == nil {
			t.Fatalf("%s was fetched", address)
		}
	}
	if _, err := client.Fetch(context.Background(), server.URL+"/x", &out, 10, time.Second); err == nil {
		t.Fatal("a redirect was taken as the image")
	}
}

// A signed answer comes whole through the client, and Fields decides its shape as the agent reads it: a member more, a
// member twice or another member is refused, a second value already by the client; the one member is taken whatever
// its value, whose check is the caller's (agent.resultState).
func TestASignedAnswerOfAnotherShapeIsRefusedByItsFields(t *testing.T) {
	h := &hubDouble{sign: true, status: http.StatusOK}
	client := setup(t, h)
	for _, c := range []struct {
		body string
		ok   bool
	}{
		{`{"state":"done"}`, true},
		{`{"state":["done"]}`, true},
		{`{"state":"done","extra":1}`, false},
		{`{"state":"done","state":"failed"}`, false},
		{`{"state":"done"} {}`, false},
		{`{"other":"done"}`, false},
	} {
		h.body = c.body
		var answer json.RawMessage
		err := client.Call(context.Background(), "POST", "/v1/device/launcher/orders/x/result", map[string]any{}, &answer)
		if err != nil {
			if c.ok {
				t.Errorf("%s: %v", c.body, err)
			}
			continue
		}
		if _, got := Fields(answer, "state"); got != c.ok {
			t.Errorf("%s: Fields gave %v", c.body, got)
		}
	}
}

// A redirect that names a real target on the same trusted server, which would answer 200: neither a call of the hub nor
// the fetch of an image follows it - the target is never asked - and neither takes the redirect as its answer.
func TestARedirectToARealTargetIsNeverFollowed(t *testing.T) {
	h := &hubDouble{sign: true, status: http.StatusFound, body: `{}`}
	client, server := setupServer(t, h)
	h.location = server.URL + "/target"
	var answer struct {
		OpenOrders int `json:"open_orders"`
	}
	if err := client.Call(context.Background(), "POST", "/v1/device/launcher/report", map[string]int{}, &answer); err == nil ||
		answer.OpenOrders != 0 {
		t.Fatalf("a call took the redirect: %v %+v", err, answer)
	}
	var out bytes.Buffer
	if _, err := client.Fetch(context.Background(), server.URL+"/x", &out, 64, time.Second); err == nil || out.Len() != 0 {
		t.Fatalf("a fetch took the redirect: %v %q", err, out.String())
	}
	if asked := h.targeted.Load(); asked != 0 {
		t.Fatalf("the target of the redirect was asked %d times", asked)
	}
}

func TestTheTransportUsesNoProxyAndFollowsNoRedirect(t *testing.T) {
	client := setup(t, &hubDouble{})
	transport := client.http.Transport.(*http.Transport)
	if transport.Proxy != nil || client.http.CheckRedirect == nil || transport.ResponseHeaderTimeout == 0 {
		t.Fatal("the transport must have no proxy, no redirect and a deadline")
	}
}

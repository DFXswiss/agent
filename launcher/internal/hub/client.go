// Package hub is the launcher's one outbound connection to the hub (ADR-2020 section 4, L4, L8).
//
// Every request is signed with the device key like every device request (agent-request-v1, 03-api.md section 1):
// `Agent-Key`, `Agent-Time`, `Agent-Nonce` and `Agent-Signature` over the eight lines label, key ID, method, the hub's
// host line, the target, the time, the nonce and the SHA-256 of the body. Every answer must carry the hub's signature
// (agent-response-v1) by the pinned hub key within 120 seconds, except the bytes of an image download, which the
// launcher checks by their SHA-256 instead. Every request has a deadline, DNS is resolved by Go's own resolver under
// the same deadline (no system service, no thread left waiting), no proxy is used and no redirect is followed. The
// launcher opens no listening socket.
package hub

import (
	"bytes"
	"context"
	"crypto/ed25519"
	"crypto/rand"
	"crypto/sha256"
	"crypto/tls"
	"crypto/x509"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"

	"github.com/DFXswiss/agent/launcher/internal/config"
)

const (
	// RequestTimeout is the deadline of one request with its answer.
	RequestTimeout = 30 * time.Second
	// DialTimeout bounds the DNS resolution and the TCP connection.
	DialTimeout = 10 * time.Second
	// MaxAnswer is the largest answer of a control request.
	MaxAnswer = 1 << 20
	// TimeWindow is the allowed distance of the hub's time.
	TimeWindow    = 120 * time.Second
	requestLabel  = "agent-request-v1"
	responseLabel = "agent-response-v1"
	nonceBytes    = 16
)

var (
	hubKeyIDPattern = regexp.MustCompile(`^[a-z0-9-]{1,64}$`)
	codePattern     = regexp.MustCompile(`^[a-z][a-z0-9_]{0,63}$`)
)

// RetryAfterMax bounds the pause a hub's Retry-After asks for (agent_runner.sync.http.RETRY_AFTER_MAX_S, the bound
// of the runner's client).
const RetryAfterMax = 3600 * time.Second

// Refusal is a signed answer of the hub with a status of 400 or above, with the pause its Retry-After asks for
// (0 without one).
type Refusal struct {
	Status     int
	Code       string
	RetryAfter time.Duration
}

func (r *Refusal) Error() string { return fmt.Sprintf("hub refused: %d %s", r.Status, r.Code) }

// Refused is true for a refusal of the request itself: a status below 500 other than 429 (rate_limited, sent again
// after its Retry-After). It shows nothing about what the hub holds: only the caller knows which codes of a route are
// final (agent.ResultFinal).
func (r *Refusal) Refused() bool { return r.Status < 500 && r.Status != http.StatusTooManyRequests }

// retryAfter is the pause of a Retry-After of whole seconds, at least one second and at most RetryAfterMax, as the
// runner's client reads it; 0 for none or another form.
func retryAfter(header http.Header) time.Duration {
	value := header.Get("Retry-After")
	// nine digits at most, so the seconds fit a duration; a longer value is far above RetryAfterMax anyway
	if value == "" || strings.Trim(value, "0123456789") != "" {
		return 0
	}
	if len(value) > 9 {
		return RetryAfterMax
	}
	// one to nine ASCII digits always parse as an int64
	seconds, _ := strconv.ParseInt(value, 10, 64)
	return min(max(time.Duration(seconds)*time.Second, time.Second), RetryAfterMax)
}

// ErrUnsigned is an answer without a valid signature of the pinned hub key.
var ErrUnsigned = errors.New("hub: answer not signed by the pinned hub key")

// ErrUndecodable is a 2xx answer the pinned hub key signed whose body does not decode into the caller's value (no JSON,
// or JSON of another type): the hub answered and authenticated it, so it is no failure of the connection or of the
// signature, and what an answer outside its contract means is the caller's (agent.postResults puts the result behind
// the others, as for JSON of another shape).
var ErrUndecodable = errors.New("hub: a signed answer that does not decode")

// Client signs requests and checks answers.
type Client struct {
	origin string
	host   string
	keyID  string
	key    ed25519.PrivateKey
	hubKey ed25519.PublicKey
	http   *http.Client
	// Now is the clock of the signatures (tests set it).
	Now func() time.Time
}

// New is a client of the hub at hubURL; roots, when not nil, are the only roots trusted for its TLS certificate.
func New(hubURL, keyID string, key ed25519.PrivateKey, hubKey ed25519.PublicKey, roots *x509.CertPool) (*Client, error) {
	origin, host, err := config.Origin(hubURL)
	if err != nil {
		return nil, err
	}
	resolver := &net.Resolver{PreferGo: true}
	dialer := &net.Dialer{Timeout: DialTimeout, Resolver: resolver, KeepAlive: 30 * time.Second}
	transport := &http.Transport{
		Proxy:                 nil,
		DialContext:           dialer.DialContext,
		TLSClientConfig:       &tls.Config{RootCAs: roots, MinVersion: tls.VersionTLS12},
		TLSHandshakeTimeout:   DialTimeout,
		ResponseHeaderTimeout: RequestTimeout,
		MaxIdleConns:          2,
		MaxIdleConnsPerHost:   2,
		MaxConnsPerHost:       4,
		IdleConnTimeout:       60 * time.Second,
		DisableCompression:    true,
	}
	client := &http.Client{
		Transport: transport,
		CheckRedirect: func(*http.Request, []*http.Request) error {
			return http.ErrUseLastResponse
		},
	}
	return &Client{origin: origin, host: host, keyID: keyID, key: key, hubKey: hubKey, http: client, Now: time.Now}, nil
}

// Roots reads a PEM file of roots (config ca_file).
func Roots(pem []byte) (*x509.CertPool, error) {
	pool := x509.NewCertPool()
	if !pool.AppendCertsFromPEM(pem) {
		return nil, errors.New("hub: the CA file holds no certificate")
	}
	return pool, nil
}

func b64u(raw []byte) string { return base64.RawURLEncoding.EncodeToString(raw) }

func sha256Hex(data []byte) string {
	sum := sha256.Sum256(data)
	return hex.EncodeToString(sum[:])
}

func stamp(moment time.Time) string { return moment.UTC().Format("2006-01-02T15:04:05Z") }

// RequestText is the text a device signs (agent_core.signing.request_text).
func RequestText(keyID, method, host, target, agentTime, nonce, bodyHash string) []byte {
	return []byte(strings.Join([]string{requestLabel, keyID, method, host, target, agentTime, nonce, bodyHash}, "\n"))
}

// ResponseText is the text the hub signs (agent_core.signing.response_text).
func ResponseText(keyID, nonce, agentTime string, status int, hubTime, bodyHash string) []byte {
	return []byte(strings.Join([]string{responseLabel, keyID, nonce, agentTime, fmt.Sprint(status), hubTime, bodyHash}, "\n"))
}

type signed struct {
	nonce, agentTime string
}

func (c *Client) request(ctx context.Context, method, target string, body []byte) (*http.Request, signed, error) {
	return c.requestTo(ctx, c.origin, c.host, method, target, body)
}

// requestTo is a request signed with the device key for the host line host of origin (the hub's, or the host of an
// image address the hub signed into an order).
func (c *Client) requestTo(ctx context.Context, origin, host, method, target string, body []byte) (*http.Request, signed, error) {
	if !strings.HasPrefix(target, "/") {
		return nil, signed{}, errors.New("hub: target must be an absolute path")
	}
	nonceRaw := make([]byte, nonceBytes)
	// crypto/rand.Read never fails (it ends the program instead)
	_, _ = rand.Read(nonceRaw)
	sign := signed{nonce: b64u(nonceRaw), agentTime: stamp(c.Now())}
	text := RequestText(c.keyID, method, host, target, sign.agentTime, sign.nonce, sha256Hex(body))
	request, err := http.NewRequestWithContext(ctx, method, origin+target, bytes.NewReader(body))
	if err != nil {
		return nil, signed{}, err
	}
	request.Header.Set("Agent-Key", c.keyID)
	request.Header.Set("Agent-Time", sign.agentTime)
	request.Header.Set("Agent-Nonce", sign.nonce)
	request.Header.Set("Agent-Signature", b64u(ed25519.Sign(c.key, text)))
	request.Header.Set("Accept-Encoding", "identity")
	request.Header.Set("User-Agent", "agent-launcher")
	if body != nil {
		request.Header.Set("Content-Type", "application/json")
	}
	return request, sign, nil
}

func (c *Client) verify(sign signed, status int, header http.Header, body []byte) error {
	keys, times, sigs := header.Values("Agent-Hub-Key"), header.Values("Agent-Hub-Time"), header.Values("Agent-Hub-Signature")
	if len(keys) != 1 || len(times) != 1 || len(sigs) != 1 || !hubKeyIDPattern.MatchString(keys[0]) {
		return ErrUnsigned
	}
	hubTime, err := time.Parse("2006-01-02T15:04:05Z", times[0])
	if err != nil {
		return ErrUnsigned
	}
	sig, err := base64.RawURLEncoding.Strict().DecodeString(sigs[0])
	if err != nil || len(sig) != ed25519.SignatureSize {
		return ErrUnsigned
	}
	text := ResponseText(c.keyID, sign.nonce, sign.agentTime, status, times[0], sha256Hex(body))
	if !ed25519.Verify(c.hubKey, text, sig) {
		return ErrUnsigned
	}
	if distance := c.Now().Sub(hubTime); distance > TimeWindow || distance < -TimeWindow {
		return errors.New("hub: the answer's time lies outside the window")
	}
	return nil
}

// Call sends one signed request with a JSON body (nil for none) and returns the JSON object of a 2xx answer; a signed
// 2xx answer that does not decode into into is ErrUndecodable.
func (c *Client) Call(ctx context.Context, method, target string, body any, into any) error {
	var raw []byte
	if body != nil {
		var err error
		if raw, err = json.Marshal(body); err != nil {
			return err
		}
	}
	ctx, cancel := context.WithTimeout(ctx, RequestTimeout)
	defer cancel()
	request, sign, err := c.request(ctx, method, target, raw)
	if err != nil {
		return err
	}
	response, err := c.http.Do(request)
	if err != nil {
		return fmt.Errorf("hub: %w", err)
	}
	defer response.Body.Close()
	answer, err := io.ReadAll(io.LimitReader(response.Body, MaxAnswer+1))
	if err != nil {
		return fmt.Errorf("hub: %w", err)
	}
	if len(answer) > MaxAnswer {
		return errors.New("hub: answer too large")
	}
	if err := c.verify(sign, response.StatusCode, response.Header, answer); err != nil {
		return err
	}
	if response.StatusCode >= 400 {
		return &Refusal{Status: response.StatusCode, Code: refusalCode(answer), RetryAfter: retryAfter(response.Header)}
	}
	if response.StatusCode < 200 || response.StatusCode > 299 {
		return fmt.Errorf("hub: status %d", response.StatusCode)
	}
	if into == nil {
		return nil
	}
	if err := json.Unmarshal(answer, into); err != nil {
		return fmt.Errorf("%w: %w", ErrUndecodable, err)
	}
	return nil
}

// Fields reads body as exactly one JSON object with nothing after it whose member names are each one of names,
// compared exactly (no other case), and each at most once; it returns the raw value of every member, and false for any
// other body. json.Unmarshal would take a member of no listed name, a name of another case and a repeated name, so
// every answer that ends a result or a snapshot, and every refusal's code, is read with Fields; which names are
// required is the caller's.
func Fields(body []byte, names ...string) (map[string]json.RawMessage, bool) {
	decoder := json.NewDecoder(bytes.NewReader(body))
	if token, err := decoder.Token(); err != nil || token != json.Delim('{') {
		return nil, false
	}
	values := map[string]json.RawMessage{}
	for decoder.More() {
		token, err := decoder.Token()
		name, isName := token.(string)
		if err != nil || !isName || !slices.Contains(names, name) {
			return nil, false
		}
		if _, repeated := values[name]; repeated {
			return nil, false
		}
		var value json.RawMessage
		if err := decoder.Decode(&value); err != nil {
			return nil, false
		}
		values[name] = value
	}
	if token, err := decoder.Token(); err != nil || token != json.Delim('}') {
		return nil, false
	}
	if _, err := decoder.Token(); err != io.EOF {
		return nil, false
	}
	return values, true
}

// refusalCode is the code of a signed error body of the hub's one shape (agent_hub.errors.error_body): exactly the
// member `error` with a code and at most the member `detail` with an object; "unknown" for any other body, so no
// refusal with another body is taken for one of agent.ResultFinal.
func refusalCode(body []byte) string {
	fields, ok := Fields(body, "error", "detail")
	raw, named := fields["error"]
	var code string
	if !ok || !named || json.Unmarshal(raw, &code) != nil || !codePattern.MatchString(code) {
		return "unknown"
	}
	if detail, given := fields["detail"]; given && !bytes.HasPrefix(bytes.TrimSpace(detail), []byte("{")) {
		return "unknown"
	}
	return code
}

// Fetch writes the body of a GET of an image address to out, at most limit bytes, within timeout (ADR-2020 section 3
// point 1, D-2020-8). The address comes from the hub's signed start order (`$defs/start_image` address): https only,
// no user information, the host taken from the address; the request is signed with the device key like a request to
// the hub (agent-request-v1 with that host's line), no proxy is used and no redirect is followed. The bytes are not
// signed: the caller checks their size and SHA-256 before use. The hub itself serves no image.
func (c *Client) Fetch(ctx context.Context, address string, out io.Writer, limit int64, timeout time.Duration) (int64, error) {
	parsed, err := url.Parse(address)
	if err != nil || parsed.Scheme != "https" || parsed.User != nil || parsed.Fragment != "" || parsed.Host == "" {
		return 0, errors.New("hub: an image address must be https without user information")
	}
	origin, host, err := config.Origin(parsed.Scheme + "://" + parsed.Host)
	if err != nil {
		return 0, err
	}
	target := parsed.EscapedPath()
	if target == "" {
		target = "/"
	}
	if parsed.RawQuery != "" {
		target += "?" + parsed.RawQuery
	}
	ctx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	request, _, err := c.requestTo(ctx, origin, host, http.MethodGet, target, nil)
	if err != nil {
		return 0, err
	}
	response, err := c.http.Do(request)
	if err != nil {
		return 0, fmt.Errorf("hub: %w", err)
	}
	defer response.Body.Close()
	if response.StatusCode != http.StatusOK {
		return 0, fmt.Errorf("hub: image answer %d", response.StatusCode)
	}
	written, err := io.Copy(out, io.LimitReader(response.Body, limit+1))
	if err != nil {
		return written, fmt.Errorf("hub: %w", err)
	}
	if written > limit {
		return written, errors.New("hub: image larger than its order says")
	}
	return written, nil
}

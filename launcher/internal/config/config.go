// Package config is the launcher's fixed configuration (ADR-2020 sections 4 and 6, L5, L6, L8, D-2020-16).
//
// The numeric IDs of the launcher account are compiled in (UID, GID): the drop of L1 happens before any file is read.
// Everything else comes from one JSON file at Path, written once by the installation (ML-08) and never changed by a
// process at run time; the identity of the device (its key, A25 point 2) lies in the launcher's own home in the
// format of the runner's identity files (05-runner.md section 1.4), readable only by the launcher account.
package config

import (
	"bytes"
	"crypto/ed25519"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"syscall"

	"github.com/DFXswiss/agent/launcher/internal/whole"
)

const (
	// UID and GID are the numeric IDs of the one launcher account (L6). The installation creates the account with
	// exactly these IDs and refuses when either is taken; the launcher never resolves a name (L1).
	UID = 470
	GID = 470
	// Path is the configuration file the installation writes (root-owned, 0644).
	Path = "/Library/Application Support/DFXAgentLauncher/config.json"
	// Schema names the version of the configuration file.
	Schema = "launcher-config/v1"
	// MaxVMs is the largest number of VMs any class table allows on one device (contracts/launcher/objects.json,
	// instances at most 64).
	MaxVMs  = 64
	maxFile = 64 << 10
)

// Networks are the closed list of VM networks the installation may load (L8, open decision O-2020-2): `user` is
// Lima's user-mode network, `vznat` Lima's vzNAT network.
var Networks = []string{"user", "vznat"}

// Config is the content of the configuration file.
type Config struct {
	Schema string `json:"schema"`
	// HubURL is the hub's origin, https (or loopback http of a test hub).
	HubURL string `json:"hub_url"`
	// Home is the launcher's own directory: identity/, images/, lima/ (LIMA_HOME), run/ and the log.
	Home string `json:"home"`
	// Limactl is the absolute path of the pinned limactl.
	Limactl string `json:"limactl"`
	// MaxVMs is the most VMs the class table of this device allows; it sizes RLIMIT_NPROC (L2, D-2020-12).
	MaxVMs int `json:"max_vms"`
	// Network is one of Networks, loaded once at the installation (L8).
	Network string `json:"network"`
	// CAFile is the PEM file of the pinned roots the launcher trusts for the hub and the image addresses
	// (images/launcher/hub-roots.pem, installed by install.sh); with it the TLS check needs no system service (L4).
	CAFile string `json:"ca_file"`
}

// LimaHome is LIMA_HOME: Lima's instance directories are the state of the VMs (L5).
func (c Config) LimaHome() string { return filepath.Join(c.Home, "lima") }

// Images is the directory of the images the launcher holds, one file per SHA-256 (D-2020-8).
func (c Config) Images() string { return filepath.Join(c.Home, "images") }

// Run is the directory of the short-lived files of a start (the template of one limactl create).
func (c Config) Run() string { return filepath.Join(c.Home, "run") }

// Log is the one log file of fixed size (L9).
func (c Config) Log() string { return filepath.Join(c.Home, "launcher.log") }

// IdentityDir holds device.json and keys/device.key.
func (c Config) IdentityDir() string { return filepath.Join(c.Home, "identity") }

// ReadFile reads a small regular file of the installation (the configuration, the pinned roots) without following a
// symbolic link at its last element: it belongs to root or to the reading account, and no group or other may write it.
func ReadFile(path string, limit int64) ([]byte, error) {
	return read(path, limit, 0o022, []int{0, os.Geteuid()})
}

// readPrivate reads a file of the device's identity: it belongs to owner (the reading account) and no group or other
// may read, write or run it (0600 or narrower, ADR-2020 section 4), as the runner's identity reader demands
// (agent_runner.identity).
func readPrivate(path string, limit int64, owner int) ([]byte, error) {
	return read(path, limit, 0o077, []int{owner})
}

// read reads a small regular file whose owner is one of owners and whose mode has none of the bits denied. It opens the
// file with whole.Open: without following a link at its last element and without blocking, so a FIFO or a device is
// refused at once and never holds the start before the watchdog runs. Kind, owner and mode are read from the opened
// descriptor (fstat), before a byte of the file is read, so no rename in between counts.
func read(path string, limit int64, denied os.FileMode, owners []int) ([]byte, error) {
	file, info, err := whole.Open(path)
	if err != nil {
		return nil, fmt.Errorf("open %s: %w", path, err)
	}
	defer file.Close()
	if !info.Mode().IsRegular() {
		return nil, fmt.Errorf("%s is no regular file", path)
	}
	owner := uid(info)
	owned := false
	for _, candidate := range owners {
		owned = owned || owner == int64(candidate)
	}
	if !owned {
		return nil, fmt.Errorf("%s belongs to UID %d, not to one of %v", path, owner, owners)
	}
	if mode := info.Mode().Perm(); mode&denied != 0 {
		return nil, fmt.Errorf("%s has mode %04o, wider than %04o", path, mode, 0o777&^denied)
	}
	data, err := io.ReadAll(io.LimitReader(file, limit+1))
	if err != nil || int64(len(data)) > limit {
		return nil, fmt.Errorf("%s is unreadable or larger than %d bytes", path, limit)
	}
	return data, nil
}

// uid is the owner of the file info describes, as the file system names it, and -1 - the UID of no account - when info
// names none: an os.FileInfo of a Unix file always carries a *syscall.Stat_t, an os.FileInfo of no Unix file does not.
func uid(info os.FileInfo) int64 {
	if stat, ok := info.Sys().(*syscall.Stat_t); ok {
		return int64(stat.Uid)
	}
	return -1
}

// strict decodes exactly one JSON value of known fields: after it only white space may follow, so a further value and a
// stray `]` or `}` are refused alike (a further token, also an invalid one, is no io.EOF).
func strict(data []byte, into any) error {
	decoder := json.NewDecoder(bytes.NewReader(data))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(into); err != nil {
		return err
	}
	if _, err := decoder.Token(); !errors.Is(err, io.EOF) {
		return errors.New("trailing data")
	}
	return nil
}

// Load reads and checks the configuration file.
func Load(path string) (Config, error) {
	data, err := ReadFile(path, maxFile)
	if err != nil {
		return Config{}, err
	}
	return Parse(data)
}

// Parse checks the configuration (Load).
func Parse(data []byte) (Config, error) {
	var config Config
	if err := strict(data, &config); err != nil {
		return Config{}, fmt.Errorf("config: %w", err)
	}
	if config.Schema != Schema {
		return Config{}, fmt.Errorf("config: schema %q is not %q", config.Schema, Schema)
	}
	if _, _, err := Origin(config.HubURL); err != nil {
		return Config{}, fmt.Errorf("config: hub_url: %w", err)
	}
	for name, path := range map[string]string{"home": config.Home, "limactl": config.Limactl} {
		if !filepath.IsAbs(path) || filepath.Clean(path) != path {
			return Config{}, fmt.Errorf("config: %s must be a clean absolute path", name)
		}
	}
	// the pinned roots of the hub's chain: with them Go verifies the hub's certificate itself, no system service
	// (Security.framework, trustd) takes part in a request (L4)
	if !filepath.IsAbs(config.CAFile) || filepath.Clean(config.CAFile) != config.CAFile {
		return Config{}, errors.New("config: ca_file must be a clean absolute path")
	}
	if config.MaxVMs < 1 || config.MaxVMs > MaxVMs {
		return Config{}, fmt.Errorf("config: max_vms must be 1 to %d", MaxVMs)
	}
	known := false
	for _, network := range Networks {
		known = known || config.Network == network
	}
	if !known {
		return Config{}, fmt.Errorf("config: network %q is none of %v", config.Network, Networks)
	}
	return config, nil
}

var defaultPorts = map[string]string{"http": "80", "https": "443"}

// Origin is the scheme and host of a hub URL and its host line as the hub signs it (agent_core.signing,
// agent_runner.sync.http.hub_origin): the lower-case host, an IPv6 address in brackets, and `:port` only when the port
// is not the scheme's default. HTTP is allowed only for a loopback test hub.
func Origin(raw string) (origin, host string, err error) {
	parsed, err := url.Parse(raw)
	if err != nil {
		return "", "", err
	}
	port, known := defaultPorts[parsed.Scheme]
	if !known || parsed.User != nil || parsed.RawQuery != "" || parsed.Fragment != "" || strings.ContainsAny(raw, "?#") {
		return "", "", errors.New("must be http(s)://host[:port]")
	}
	if parsed.Path != "" && parsed.Path != "/" {
		return "", "", errors.New("must carry no path")
	}
	name := strings.ToLower(parsed.Hostname())
	if name == "" {
		return "", "", errors.New("has no host")
	}
	if parsed.Scheme == "http" && name != "127.0.0.1" && name != "localhost" && name != "::1" {
		return "", "", errors.New("http only for a loopback test hub")
	}
	host = name
	if strings.Contains(name, ":") {
		host = "[" + name + "]"
	}
	if parsed.Port() != "" && parsed.Port() != port {
		host += ":" + parsed.Port()
	}
	return parsed.Scheme + "://" + host, host, nil
}

// Identity is the device's identity: its ID, its signing key and the pinned hub key (A25 point 2, section 4).
type Identity struct {
	DeviceID string
	KeyID    string
	Key      ed25519.PrivateKey
	HubKey   ed25519.PublicKey
	HubURL   string
}

var (
	deviceIDPattern = regexp.MustCompile(`^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$`)
	// enrolledPattern is the runner's time of an enrollment (agent_runner.identity _TIME_RE, its digits ASCII)
	enrolledPattern = regexp.MustCompile(`^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z$`)
)

// kemSize is the size of the device's X25519 private key (agent_runner.identity _RAW_KEY_LENGTH).
const kemSize = 32

type deviceFile struct {
	DeviceID   string `json:"device_id"`
	Kind       string `json:"kind"`
	HubURL     string `json:"hub_url"`
	HubKey     string `json:"hub_key"`
	EnrolledAt string `json:"enrolled_at"`
}

// keyFile is device.key; V is a number, as the runner compares it (1 and 1.0 alike, no bool, no text).
type keyFile struct {
	Kem string  `json:"kem"`
	Sig string  `json:"sig"`
	V   float64 `json:"v"`
}

// closed checks that data is one JSON object of exactly the fields texts and others, each present, and each of texts a
// JSON string (null included in none), as the runner's reader demands (agent_runner.identity parse_device, parse_keys).
func closed(data []byte, texts []string, others ...string) error {
	var found map[string]json.RawMessage
	if err := strict(data, &found); err != nil {
		return err
	}
	if len(found) != len(texts)+len(others) {
		return errors.New("not exactly its fields")
	}
	for _, name := range others {
		if _, ok := found[name]; !ok {
			return fmt.Errorf("no field %s", name)
		}
	}
	for _, name := range texts {
		if raw, ok := found[name]; !ok || len(raw) == 0 || raw[0] != '"' {
			return fmt.Errorf("%s is no string", name)
		}
	}
	return nil
}

// b64u is the raw key of text in canonical base64url without padding, of exactly size bytes, as the runner's
// b64u_decode (agent_runner.encoding) takes it: Go's decoder skips a carriage return and a line feed anywhere in its
// input, so the key's encoding must give text back exactly - no character outside the alphabet, no padding, no other
// trailing bits.
func b64u(text string, size int) ([]byte, error) {
	raw, err := base64.RawURLEncoding.Strict().DecodeString(text)
	if err != nil || len(raw) != size || base64.RawURLEncoding.EncodeToString(raw) != text {
		return nil, fmt.Errorf("not b64u of %d bytes", size)
	}
	return raw, nil
}

// LoadIdentity reads device.json and keys/device.key of dir (the runner's format, agent_runner.identity) and checks
// that the device is a platform device of hubURL. Both files belong to the reading account with mode 0600 or narrower,
// and keys is a directory, no symbolic link; anything else is refused before the key is read.
func LoadIdentity(dir, hubURL string) (Identity, error) {
	return loadIdentity(dir, hubURL, os.Geteuid())
}

// loadIdentity is LoadIdentity for the account owner (tests name another to reach a file of a wrong owner).
func loadIdentity(dir, hubURL string, owner int) (Identity, error) {
	data, err := readPrivate(filepath.Join(dir, "device.json"), maxFile, owner)
	if err != nil {
		return Identity{}, err
	}
	var device deviceFile
	if err := closed(data, []string{"device_id", "enrolled_at", "hub_key", "hub_url", "kind"}); err != nil {
		return Identity{}, fmt.Errorf("device.json: %w", err)
	}
	if err := strict(data, &device); err != nil {
		return Identity{}, fmt.Errorf("device.json: %w", err)
	}
	if !deviceIDPattern.MatchString(device.DeviceID) || device.Kind != "platform" {
		return Identity{}, errors.New("device.json: no platform device of this hub")
	}
	if !enrolledPattern.MatchString(device.EnrolledAt) {
		return Identity{}, errors.New("device.json: enrolled_at is no time of the runner's form")
	}
	want, _, err := Origin(hubURL)
	if err != nil {
		return Identity{}, err
	}
	if got, _, err := Origin(device.HubURL); err != nil || got != want {
		return Identity{}, errors.New("device.json: enrolled at another hub")
	}
	hubKey, err := b64u(device.HubKey, ed25519.PublicKeySize)
	if err != nil {
		return Identity{}, fmt.Errorf("device.json: hub_key %w", err)
	}
	if info, err := os.Lstat(filepath.Join(dir, "keys")); err != nil || !info.IsDir() {
		return Identity{}, errors.New("identity: keys is no directory")
	}
	data, err = readPrivate(filepath.Join(dir, "keys", "device.key"), maxFile, owner)
	if err != nil {
		return Identity{}, err
	}
	var keys keyFile
	if err := closed(data, []string{"kem", "sig"}, "v"); err != nil {
		return Identity{}, fmt.Errorf("device.key: %w", err)
	}
	if err := strict(data, &keys); err != nil || keys.V != 1 {
		return Identity{}, errors.New("device.key: not version 1")
	}
	// the launcher signs with sig alone; kem is checked as the runner checks it, so both read the same files alike
	if _, err := b64u(keys.Kem, kemSize); err != nil {
		return Identity{}, fmt.Errorf("device.key: kem %w", err)
	}
	seed, err := b64u(keys.Sig, ed25519.SeedSize)
	if err != nil {
		return Identity{}, fmt.Errorf("device.key: sig %w", err)
	}
	// the pattern of the device ID leaves 32 lower-case hex digits once its dashes go
	return Identity{
		DeviceID: device.DeviceID,
		KeyID:    "device." + strings.ReplaceAll(device.DeviceID, "-", ""),
		Key:      ed25519.NewKeyFromSeed(seed),
		HubKey:   ed25519.PublicKey(hubKey),
		HubURL:   want,
	}, nil
}

package config

import (
	"crypto/ed25519"
	"encoding/base64"
	"encoding/json"
	"errors"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"
)

const good = `{"schema":"launcher-config/v1","hub_url":"https://hub.example","home":"/var/agent-launcher",` +
	`"limactl":"/opt/agent-launcher/lima/bin/limactl","max_vms":16,"network":"user",` +
	`"ca_file":"/Library/Application Support/DFXAgentLauncher/hub-roots.pem"}`

func TestTheConfigurationIsClosed(t *testing.T) {
	config, err := Parse([]byte(good))
	if err != nil || config.LimaHome() != "/var/agent-launcher/lima" || config.MaxVMs != 16 {
		t.Fatalf("%+v %v", config, err)
	}
	for _, bad := range []string{
		strings.Replace(good, `"network":"user"`, `"network":"bridged"`, 1),
		strings.Replace(good, `"max_vms":16`, `"max_vms":65`, 1),
		strings.Replace(good, `"home":"/var/agent-launcher"`, `"home":"relative"`, 1),
		strings.Replace(good, `https://hub.example`, `http://hub.example`, 1),
		strings.Replace(good, `https://hub.example`, `https://hub.example/path`, 1),
		strings.Replace(good, `}`, `,"user_name":"agent"}`, 1),
		strings.Replace(good, `launcher-config/v1`, `launcher-config/v2`, 1),
		// without the pinned roots the TLS check would ask a system service
		strings.Replace(good, `,"ca_file":"/Library/Application Support/DFXAgentLauncher/hub-roots.pem"`, ``, 1),
		strings.Replace(good, `"ca_file":"/Library`, `"ca_file":"Library`, 1),
		// one value only: a further value, a stray closing delimiter or anything invalid after it is refused
		good + `]`,
		good + `}`,
		good + "\n ]",
		good + `{}`,
		good + ` 1`,
		good + ` x`,
	} {
		if _, err := Parse([]byte(bad)); err == nil {
			t.Errorf("accepted %s", bad)
		}
	}
	if _, err := Parse([]byte(good + " \n\t")); err != nil {
		t.Fatalf("white space after the value was refused: %v", err)
	}
	if UID <= 0 || UID >= 500 || GID <= 0 || GID >= 500 {
		t.Fatal("the launcher account is a hidden account below 500 with fixed numeric IDs")
	}
}

func TestTheHostLineIsTheHubs(t *testing.T) {
	for url, want := range map[string]string{
		"https://Hub.Example":      "hub.example",
		"https://hub.example:443":  "hub.example",
		"https://hub.example:8443": "hub.example:8443",
		"http://127.0.0.1:8080":    "127.0.0.1:8080",
	} {
		if _, host, err := Origin(url); err != nil || host != want {
			t.Errorf("%s: %s %v", url, host, err)
		}
	}
}

func TestTheIdentityIsReadInTheRunnersFormat(t *testing.T) {
	dir := t.TempDir()
	hub, _, _ := ed25519.GenerateKey(nil)
	seed := make([]byte, 32)
	b64 := base64.RawURLEncoding.EncodeToString
	os.MkdirAll(filepath.Join(dir, "keys"), 0o700)
	os.WriteFile(filepath.Join(dir, "device.json"), []byte(`{"device_id":"0193002d-0000-7000-8000-000000000001",`+
		`"enrolled_at":"2026-12-23T12:00:00.000Z","hub_key":"`+b64(hub)+`","hub_url":"https://hub.example","kind":"platform"}`), 0o600)
	os.WriteFile(filepath.Join(dir, "keys", "device.key"), []byte(`{"kem":"`+b64(seed)+`","sig":"`+b64(seed)+`","v":1}`), 0o600)
	id, err := LoadIdentity(dir, "https://hub.example")
	if err != nil {
		t.Fatal(err)
	}
	if id.KeyID != "device.0193002d000070008000000000000001" || !id.HubKey.Equal(hub) || len(id.Key) != ed25519.PrivateKeySize {
		t.Fatalf("%+v", id)
	}
	if _, err := LoadIdentity(dir, "https://other.example"); err == nil {
		t.Fatal("an identity of another hub was taken")
	}
	os.Symlink(filepath.Join(dir, "device.json"), filepath.Join(dir, "link.json"))
	if _, err := ReadFile(filepath.Join(dir, "link.json"), 1024); err == nil {
		t.Fatal("a symbolic link was followed")
	}
}

const validDevice = `{"device_id":"0193002d-0000-7000-8000-000000000001","enrolled_at":"2026-12-23T12:00:00.000Z",` +
	`"hub_key":"HUBKEY","hub_url":"https://hub.example","kind":"platform"}`

// Every part of the identity that is not the runner's format of a platform device of this hub refuses it.
func TestAnIdentityOutsideTheFormatIsRefused(t *testing.T) {
	hub, _, _ := ed25519.GenerateKey(nil)
	b64 := base64.RawURLEncoding.EncodeToString
	device := strings.Replace(validDevice, "HUBKEY", b64(hub), 1)
	key := `{"kem":"` + b64(make([]byte, 32)) + `","sig":"` + b64(make([]byte, 32)) + `","v":1}`
	cases := []struct {
		name, device, key, hub string
	}{
		{"no device.json", "", key, "https://hub.example"},
		{"no JSON", "{", key, "https://hub.example"},
		{"a field more", strings.Replace(device, `"kind"`, `"name":"x","kind"`, 1), key, "https://hub.example"},
		{"an own device", strings.Replace(device, `"platform"`, `"org"`, 1), key, "https://hub.example"},
		{"a bad hub of the configuration", device, key, "ftp://hub.example"},
		{"a bad hub key", strings.Replace(device, b64(hub), "short", 1), key, "https://hub.example"},
		{"no device.key", device, "", "https://hub.example"},
		{"another version", device, strings.Replace(key, `"v":1`, `"v":2`, 1), "https://hub.example"},
		{"a short seed", device, strings.Replace(key, `"sig":"`+b64(make([]byte, 32)), `"sig":"AAAA`, 1), "https://hub.example"},
		{"a device ID that is first a number", strings.Replace(device, `{"device_id":`, `{"device_id":1,"device_id":`, 1),
			key, "https://hub.example"},
		{"another field in place of v", device, strings.Replace(key, `"v":1`, `"x":1`, 1), "https://hub.example"},
	}
	for _, c := range cases {
		dir := t.TempDir()
		os.MkdirAll(filepath.Join(dir, "keys"), 0o700)
		if c.device != "" {
			os.WriteFile(filepath.Join(dir, "device.json"), []byte(c.device), 0o600)
		}
		if c.key != "" {
			os.WriteFile(filepath.Join(dir, "keys", "device.key"), []byte(c.key), 0o600)
		}
		if _, err := LoadIdentity(dir, c.hub); err == nil {
			t.Errorf("%s was taken", c.name)
		}
	}
}

// The texts of testdata/identity.json, each with the verdict of the runner's reader (agent_runner.identity, checked
// against it by tests/platform/launcher/test_order_vectors.py): the launcher takes exactly the ones the runner takes, a
// device with the file's valid key and a key with its valid device.
func TestTheIdentityVectorsAreReadAsTheRunnerReadsThem(t *testing.T) {
	raw, err := os.ReadFile(filepath.Join("testdata", "identity.json"))
	if err != nil {
		t.Fatal(err)
	}
	type vector struct {
		Name  string `json:"name"`
		Text  string `json:"text"`
		Valid bool   `json:"valid"`
	}
	var vectors struct {
		HubURL  string   `json:"hub_url"`
		Device  string   `json:"device"`
		Key     string   `json:"key"`
		Devices []vector `json:"devices"`
		Keys    []vector `json:"keys"`
	}
	if err := json.Unmarshal(raw, &vectors); err != nil || len(vectors.Devices) == 0 || len(vectors.Keys) == 0 {
		t.Fatalf("the vectors: %v", err)
	}
	load := func(device, key string) error {
		dir := t.TempDir()
		if err := os.MkdirAll(filepath.Join(dir, "keys"), 0o700); err != nil {
			t.Fatal(err)
		}
		for name, text := range map[string]string{"device.json": device, filepath.Join("keys", "device.key"): key} {
			if err := os.WriteFile(filepath.Join(dir, name), []byte(text), 0o600); err != nil {
				t.Fatal(err)
			}
		}
		_, err := LoadIdentity(dir, vectors.HubURL)
		return err
	}
	for _, v := range vectors.Devices {
		if err := load(v.Text, vectors.Key); (err == nil) != v.Valid {
			t.Errorf("device %s: valid %v, the launcher gave %v", v.Name, v.Valid, err)
		}
	}
	for _, v := range vectors.Keys {
		if err := load(vectors.Device, v.Text); (err == nil) != v.Valid {
			t.Errorf("key %s: valid %v, the launcher gave %v", v.Name, v.Valid, err)
		}
	}
}

// writeIdentity writes a valid identity of a platform device of https://hub.example into dir, 0600 each.
func writeIdentity(t *testing.T, dir string) {
	t.Helper()
	hub, _, _ := ed25519.GenerateKey(nil)
	b64 := base64.RawURLEncoding.EncodeToString
	if err := os.MkdirAll(filepath.Join(dir, "keys"), 0o700); err != nil {
		t.Fatal(err)
	}
	device := strings.Replace(validDevice, "HUBKEY", b64(hub), 1)
	key := `{"kem":"` + b64(make([]byte, 32)) + `","sig":"` + b64(make([]byte, 32)) + `","v":1}`
	for name, text := range map[string]string{"device.json": device, filepath.Join("keys", "device.key"): key} {
		if err := os.WriteFile(filepath.Join(dir, name), []byte(text), 0o600); err != nil {
			t.Fatal(err)
		}
		if err := os.Chmod(filepath.Join(dir, name), 0o600); err != nil {
			t.Fatal(err)
		}
	}
}

// The identity's files belong to the reading account with mode 0600 or narrower (ADR-2020 section 4, the runner's
// identity reader): a file a group or others may use, or a file of another owner, is refused before its key is read,
// and so is a keys directory that is a symbolic link. The installation's files refuse a mode a group or others may
// write and an owner that is neither root nor the reading account.
func TestTheIdentityFilesMustBeTheAccountsAndPrivate(t *testing.T) {
	dir := t.TempDir()
	writeIdentity(t, dir)
	if _, err := LoadIdentity(dir, "https://hub.example"); err != nil {
		t.Fatal(err)
	}
	for _, name := range []string{"device.json", filepath.Join("keys", "device.key")} {
		path := filepath.Join(dir, name)
		for _, mode := range []os.FileMode{0o640, 0o604, 0o644, 0o660, 0o601, 0o610} {
			if err := os.Chmod(path, mode); err != nil {
				t.Fatal(err)
			}
			if _, err := LoadIdentity(dir, "https://hub.example"); err == nil {
				t.Errorf("%s with mode %04o was read", name, mode)
			}
		}
		if err := os.Chmod(path, 0o400); err != nil {
			t.Fatal(err)
		}
		if _, err := LoadIdentity(dir, "https://hub.example"); err != nil {
			t.Errorf("%s with mode 0400 was refused: %v", name, err)
		}
		if err := os.Chmod(path, 0o600); err != nil {
			t.Fatal(err)
		}
	}
	// the files belong to the test's account: read for another account, they are of a wrong owner
	if _, err := loadIdentity(dir, "https://hub.example", os.Geteuid()+1); err == nil ||
		!strings.Contains(err.Error(), "belongs to UID") {
		t.Fatalf("an identity of another owner was read: %v", err)
	}
	moved := filepath.Join(t.TempDir(), "keys")
	if err := os.Rename(filepath.Join(dir, "keys"), moved); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(moved, filepath.Join(dir, "keys")); err != nil {
		t.Fatal(err)
	}
	if _, err := LoadIdentity(dir, "https://hub.example"); err == nil {
		t.Fatal("a keys directory that is a symbolic link was followed")
	}
	shared := filepath.Join(t.TempDir(), "config.json")
	if err := os.WriteFile(shared, []byte(good), 0o600); err != nil {
		t.Fatal(err)
	}
	for mode, readable := range map[os.FileMode]bool{0o644: true, 0o600: true, 0o444: true, 0o664: false, 0o646: false} {
		if err := os.Chmod(shared, mode); err != nil {
			t.Fatal(err)
		}
		if _, err := Load(shared); (err == nil) != readable {
			t.Errorf("a configuration of mode %04o: %v", mode, err)
		}
	}
	if err := os.Chmod(shared, 0o644); err != nil {
		t.Fatal(err)
	}
	if _, err := read(shared, maxFile, 0o022, []int{os.Geteuid() + 1}); err == nil {
		t.Fatal("a configuration of another owner was read")
	}
}

// A FIFO without a writer in place of the configuration, the pinned roots, the device identity or the private key is
// refused at once and never waited for (whole.Open opens without blocking): the start before the watchdog cannot hang
// on it.
func TestAFIFOInPlaceOfAFileIsRefusedWithoutBlocking(t *testing.T) {
	fifo := func(path string) {
		t.Helper()
		if err := os.Remove(path); err != nil && !errors.Is(err, fs.ErrNotExist) {
			t.Fatal(err)
		}
		if err := syscall.Mkfifo(path, 0o600); err != nil {
			t.Fatal(err)
		}
	}
	refused := func(name string, call func() error) {
		t.Helper()
		ended := make(chan error, 1)
		go func() {
			ended <- call()
		}()
		select {
		case err := <-ended:
			if err == nil {
				t.Errorf("%s: a FIFO was taken", name)
			}
		case <-time.After(2 * time.Second):
			t.Fatalf("%s: the read of a FIFO blocks", name)
		}
	}
	configuration := filepath.Join(t.TempDir(), "config.json")
	fifo(configuration)
	refused("the configuration", func() error {
		_, err := Load(configuration)
		return err
	})
	roots := filepath.Join(t.TempDir(), "hub-roots.pem")
	fifo(roots)
	refused("the pinned roots", func() error {
		_, err := ReadFile(roots, 1<<20)
		return err
	})
	for _, name := range []string{"device.json", filepath.Join("keys", "device.key")} {
		dir := t.TempDir()
		writeIdentity(t, dir)
		fifo(filepath.Join(dir, name))
		refused(name, func() error {
			_, err := LoadIdentity(dir, "https://hub.example")
			return err
		})
	}
}

func TestLoadReadsTheFileAndReadFileBoundsIt(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "config.json")
	os.WriteFile(path, []byte(good), 0o644)
	if config, err := Load(path); err != nil || config.Network != "user" {
		t.Fatalf("%+v %v", config, err)
	}
	if _, err := Load(filepath.Join(dir, "missing.json")); err == nil {
		t.Fatal("a missing configuration was loaded")
	}
	if _, err := ReadFile(dir, 1024); err == nil {
		t.Fatal("a directory was read as a file")
	}
	if _, err := ReadFile(path, 10); err == nil {
		t.Fatal("a file above its bound was read")
	}
	if _, err := Parse([]byte(good + ` {}`)); err == nil {
		t.Fatal("data after the configuration was taken")
	}
	if _, err := Parse([]byte(strings.Replace(good, `"/opt/agent-launcher/lima/bin/limactl"`, `"limactl"`, 1))); err == nil {
		t.Fatal("a relative limactl was taken")
	}
}

func TestAnOriginOutsideTheRuleIsRefused(t *testing.T) {
	for _, raw := range []string{"https://%zz", "https://", "https://user@hub.example", "https://hub.example?x=1",
		"https://hub.example#x", "ftp://hub.example"} {
		if _, _, err := Origin(raw); err == nil {
			t.Errorf("%s was taken", raw)
		}
	}
	if origin, host, err := Origin("https://[::1]:8443/"); err != nil || host != "[::1]:8443" || origin != "https://[::1]:8443" {
		t.Fatalf("%s %s %v", origin, host, err)
	}
}

// ownerless is the information of a file that names no owner, as an os.FileInfo of no Unix file.
type ownerless struct{ os.FileInfo }

func (ownerless) Sys() any { return nil }

// The owner of a file is the UID its information names, and -1 - the UID of no account, so no account's file - where
// it names none.
func TestTheOwnerIsTheUIDTheFileNames(t *testing.T) {
	path := filepath.Join(t.TempDir(), "config.json")
	if err := os.WriteFile(path, []byte(good), 0o600); err != nil {
		t.Fatal(err)
	}
	info, err := os.Lstat(path)
	if err != nil {
		t.Fatal(err)
	}
	if owner := uid(info); owner != int64(os.Geteuid()) {
		t.Fatalf("the file of UID %d gave %d", os.Geteuid(), owner)
	}
	if owner := uid(ownerless{info}); owner != -1 {
		t.Fatalf("a file that names no owner gave %d", owner)
	}
}

// The directories and files of the home are the installation's (install.sh creates them).
func TestTheHomeHoldsTheLaunchersDirectoriesAndLog(t *testing.T) {
	config, err := Parse([]byte(good))
	if err != nil {
		t.Fatal(err)
	}
	for got, want := range map[string]string{
		config.LimaHome():    "/var/agent-launcher/lima",
		config.Images():      "/var/agent-launcher/images",
		config.Run():         "/var/agent-launcher/run",
		config.Log():         "/var/agent-launcher/launcher.log",
		config.IdentityDir(): "/var/agent-launcher/identity",
	} {
		if got != want {
			t.Errorf("%s, not %s", got, want)
		}
	}
}

package config

import (
	"crypto/ed25519"
	"encoding/base64"
	"os"
	"path/filepath"
	"strings"
	"testing"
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
	} {
		if _, err := Parse([]byte(bad)); err == nil {
			t.Errorf("accepted %s", bad)
		}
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

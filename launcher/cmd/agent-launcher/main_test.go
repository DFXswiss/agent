package main

// The wiring after the drop and the limits (run): each exit code of a failed start, and a launcher that runs until its
// context ends, reaping what its predecessor left first. main itself - the drop, the configuration at its fixed path
// and the limits - runs only as root on a device (identity/drop_test.go, limits/rlimit_test.go, the device rehearsal).

import (
	"context"
	"crypto/ed25519"
	"encoding/base64"
	"errors"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/DFXswiss/agent/launcher/internal/agent"
	"github.com/DFXswiss/agent/launcher/internal/config"
)

const roots = "../../../images/launcher/hub-roots.pem"

// home is a configuration over a new home with an identity of the runner's format.
func home(t *testing.T) config.Config {
	t.Helper()
	dir := t.TempDir()
	cfg := config.Config{Schema: config.Schema, HubURL: "https://127.0.0.1:1", Home: dir, Limactl: "/nonexistent/limactl",
		MaxVMs: 4, Network: "user", CAFile: roots}
	hub, _, _ := ed25519.GenerateKey(nil)
	b64 := base64.RawURLEncoding.EncodeToString
	identity := cfg.IdentityDir()
	if err := os.MkdirAll(filepath.Join(identity, "keys"), 0o700); err != nil {
		t.Fatal(err)
	}
	device := `{"device_id":"0193002d-0000-7000-8000-000000000001","enrolled_at":"2026-12-23T12:00:00.000Z","hub_key":"` +
		b64(hub) + `","hub_url":"https://127.0.0.1:1","kind":"platform"}`
	seed := b64(make([]byte, 32))
	if os.WriteFile(filepath.Join(identity, "device.json"), []byte(device), 0o600) != nil ||
		os.WriteFile(filepath.Join(identity, "keys", "device.key"), []byte(`{"kem":"`+seed+`","sig":"`+seed+`","v":1}`), 0o600) != nil {
		t.Fatal("the identity was not written")
	}
	return cfg
}

func TestEveryFailedStartHasItsExitCode(t *testing.T) {
	cases := []struct {
		name string
		edit func(cfg *config.Config)
		code int
	}{
		{"the log cannot be opened", func(cfg *config.Config) { os.MkdirAll(cfg.Log(), 0o700) }, exitLog},
		{"no identity", func(cfg *config.Config) { os.RemoveAll(cfg.IdentityDir()) }, exitKey},
		{"no pinned roots", func(cfg *config.Config) { cfg.CAFile = filepath.Join(cfg.Home, "missing.pem") }, exitConfig},
		{"roots without a certificate", func(cfg *config.Config) {
			cfg.CAFile = filepath.Join(cfg.Home, "empty.pem")
			os.WriteFile(cfg.CAFile, []byte("no certificate\n"), 0o600)
		}, exitConfig},
		{"a home it cannot write", func(cfg *config.Config) { os.WriteFile(cfg.LimaHome(), []byte("a file"), 0o600) }, exitConfig},
	}
	for _, c := range cases {
		cfg := home(t)
		c.edit(&cfg)
		if code := run(context.Background(), cfg, nil); code != c.code {
			t.Errorf("%s: exit %d, not %d", c.name, code, c.code)
		}
	}
}

// A launcher over a home that its predecessor left with a template and a call record runs until its context ends; the
// template is gone before the first round, and a crossed bound of L3 ends it with ExitLimits.
func TestALauncherRunsUntilItsContextEndsAfterItCleanedUp(t *testing.T) {
	cfg := home(t)
	if err := os.MkdirAll(cfg.Run(), 0o700); err != nil {
		t.Fatal(err)
	}
	template := filepath.Join(cfg.Run(), "vm-0000000a.yaml")
	os.WriteFile(template, []byte("content: \"boot data\"\n"), 0o600)
	os.WriteFile(filepath.Join(cfg.Run(), "call-999999.group"), []byte("999999 1.0\n"), 0o600)
	ctx, cancel := context.WithTimeout(context.Background(), 1500*time.Millisecond)
	defer cancel()
	if code := run(ctx, cfg, nil); code != 0 {
		t.Fatalf("exit %d", code)
	}
	if _, err := os.Stat(template); err == nil {
		t.Fatal("the template with the boot data stayed")
	}
	if _, err := os.Stat(filepath.Join(cfg.Run(), "call-999999.group")); err == nil {
		t.Fatal("the call record stayed")
	}
	crossed := errors.New("limits: crossed")
	code := run(context.Background(), cfg, func(launcher *agent.Agent) { launcher.Bounds = func() error { return crossed } })
	if code != agent.ExitLimits {
		t.Fatalf("exit %d", code)
	}
}

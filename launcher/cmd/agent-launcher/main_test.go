package main

// The wiring after the drop (launch, run): the configuration, the limits and each exit code of a failed start, and a
// launcher that runs until its context ends, reaping what its predecessor left first. main itself is the drop and the
// call of launch with the fixed path and limits.Apply: its exit on a failed drop and, as root, its way after a
// successful drop run here in child processes; the drop itself is identity/drop_test.go, the kernel limits are
// limits/rlimit_test.go.

import (
	"bytes"
	"context"
	"crypto/ed25519"
	"encoding/base64"
	"encoding/json"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"runtime/debug"
	"strings"
	"syscall"
	"testing"
	"time"

	"github.com/DFXswiss/agent/launcher/internal/agent"
	"github.com/DFXswiss/agent/launcher/internal/config"
	"github.com/DFXswiss/agent/launcher/internal/limits"
)

const roots = "../../../images/launcher/hub-roots.pem"

// home is a configuration over a new home with an identity of the runner's format and a copy of the pinned roots of
// the installation's mode (0644: the checkout's mode of the file is the checkout's, not the installation's).
func home(t *testing.T) config.Config {
	t.Helper()
	dir := t.TempDir()
	pem, err := os.ReadFile(roots)
	if err != nil {
		t.Fatal(err)
	}
	ca := filepath.Join(t.TempDir(), "hub-roots.pem")
	if os.WriteFile(ca, pem, 0o644) != nil || os.Chmod(ca, 0o644) != nil {
		t.Fatal("the pinned roots were not copied")
	}
	cfg := config.Config{Schema: config.Schema, HubURL: "https://127.0.0.1:1", Home: dir, Limactl: "/nonexistent/limactl",
		MaxVMs: 4, Network: "user", CAFile: ca}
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

const mainChild = "LAUNCHER_MAIN_CHILD"

// main's own path on a failed drop: as another user than root setgroups fails, and main ends at once with
// exitIdentity and names the failed step, before it reads any configuration. The real main runs in a child process (the
// test binary started again with a marker), so the test process keeps its identity and its exit.
func TestMainExitsWithExitIdentityWhenTheDropFails(t *testing.T) {
	if os.Getenv(mainChild) != "" {
		main()
		return
	}
	if os.Getuid() == 0 {
		t.Skip("as root the drop succeeds and main would go on as the launcher account")
	}
	command := exec.Command(os.Args[0], "-test.run=^TestMainExitsWithExitIdentityWhenTheDropFails$")
	command.Env = append(os.Environ(), mainChild+"=1")
	var stderr bytes.Buffer
	command.Stderr = &stderr
	err := command.Run()
	var exit *exec.ExitError
	if !errors.As(err, &exit) {
		t.Fatalf("main ended with %v, not an exit code\n%s", err, stderr.String())
	}
	if exit.ExitCode() != exitIdentity {
		t.Fatalf("main exited %d, not %d\n%s", exit.ExitCode(), exitIdentity, stderr.String())
	}
	if !strings.HasPrefix(stderr.String(), "agent-launcher: identity: setgroups: ") {
		t.Fatalf("main did not name the failed drop: %q", stderr.String())
	}
}

const rootChild = "LAUNCHER_MAIN_ROOT_CHILD"

// main's own way after a successful drop: as root the child drops to the launcher account (config.UID, config.GID)
// and runs launch with config.Path; without the configuration of a device there, main ends with exitConfig and names
// no failed drop. The drop needs root: make launcher-check runs this test once more as root (scripts/launcher/check.sh),
// as it runs TestDropAsRoot; as another user it skips.
func TestMainAsRootDropsAndExitsWithoutAConfiguration(t *testing.T) {
	if os.Getenv(rootChild) != "" {
		main()
		return
	}
	if os.Getuid() != 0 {
		t.Skip("the drop needs root: make launcher-check runs this test as root")
	}
	if _, err := os.Stat(config.Path); err == nil {
		t.Skip("this machine holds a launcher configuration: main would start the launcher")
	}
	command := exec.Command(os.Args[0], "-test.run=^TestMainAsRootDropsAndExitsWithoutAConfiguration$")
	command.Env = append(os.Environ(), rootChild+"=1")
	var stderr bytes.Buffer
	command.Stderr = &stderr
	err := command.Run()
	var exit *exec.ExitError
	if !errors.As(err, &exit) {
		t.Fatalf("main ended with %v, not an exit code\n%s", err, stderr.String())
	}
	if exit.ExitCode() != exitConfig {
		t.Fatalf("main exited %d, not %d\n%s", exit.ExitCode(), exitConfig, stderr.String())
	}
	if stderr.Len() != 0 {
		t.Fatalf("main named a failed drop: %q", stderr.String())
	}
}

func TestEveryFailedStartHasItsExitCode(t *testing.T) {
	cases := []struct {
		name string
		edit func(cfg *config.Config)
		code int
	}{
		{"the log cannot be opened", func(cfg *config.Config) { os.MkdirAll(cfg.Log(), 0o700) }, exitLog},
		{"no identity", func(cfg *config.Config) { os.RemoveAll(cfg.IdentityDir()) }, exitKey},
		{"a key others may read", func(cfg *config.Config) {
			os.Chmod(filepath.Join(cfg.IdentityDir(), "keys", "device.key"), 0o644)
		}, exitKey},
		{"pinned roots others may write", func(cfg *config.Config) { os.Chmod(cfg.CAFile, 0o666) }, exitConfig},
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
	// a call of limactl past its deadline takes a snapshot through the launcher's taker
	crossed := errors.New("limits: crossed")
	var taken uint64
	code := run(context.Background(), cfg, func(launcher *agent.Agent) {
		launcher.Bounds = func() error { return crossed }
		launcher.Lima.OnDeadline()
		taken = launcher.Evidence.Taken()
	})
	if code != agent.ExitLimits || taken != 1 {
		t.Fatalf("exit %d after %d snapshots of a deadline", code, taken)
	}
}

// keepRuntime restores the bounds of the runtime and the umask that launch sets for the process.
func keepRuntime(t *testing.T) {
	t.Helper()
	memory := debug.SetMemoryLimit(-1)
	procs := runtime.GOMAXPROCS(0)
	mask := syscall.Umask(0o022)
	syscall.Umask(mask)
	t.Cleanup(func() {
		debug.SetMemoryLimit(memory)
		// the runtime's default cap of threads
		debug.SetMaxThreads(10000)
		runtime.GOMAXPROCS(procs)
		syscall.Umask(mask)
	})
}

// launch reads the configuration, applies the limits of its class and runs the launcher: a missing or broken
// configuration exits exitConfig, a refused limit exitLimits, and a good start sets the runtime's bounds and runs until
// its context ends.
func TestLaunchReadsTheConfigurationAppliesTheLimitsAndRuns(t *testing.T) {
	keepRuntime(t)
	cfg := home(t)
	raw, _ := json.Marshal(cfg)
	path := filepath.Join(t.TempDir(), "config.json")
	if err := os.WriteFile(path, raw, 0o600); err != nil {
		t.Fatal(err)
	}
	var applied []limits.Figures
	apply := func(figures limits.Figures) error {
		applied = append(applied, figures)
		return nil
	}
	if code := launch(context.Background(), filepath.Join(t.TempDir(), "missing.json"), apply); code != exitConfig {
		t.Fatalf("a missing configuration exited %d", code)
	}
	broken := filepath.Join(t.TempDir(), "broken.json")
	os.WriteFile(broken, []byte(`{"schema":"other"}`), 0o600)
	if code := launch(context.Background(), broken, apply); code != exitConfig || len(applied) != 0 {
		t.Fatalf("a broken configuration exited %d after %d applies", code, len(applied))
	}
	refused := func(limits.Figures) error { return errors.New("setrlimit RLIMIT_NPROC: operation not permitted") }
	if code := launch(context.Background(), path, refused); code != exitLimits {
		t.Fatalf("a refused limit exited %d", code)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 1500*time.Millisecond)
	defer cancel()
	if code := launch(ctx, path, apply); code != 0 {
		t.Fatalf("a good start exited %d", code)
	}
	if len(applied) != 1 || applied[0] != limits.For(cfg.MaxVMs) {
		t.Fatalf("the limits of the class were not applied: %+v", applied)
	}
	if runtime.GOMAXPROCS(0) != limits.Procs || debug.SetMemoryLimit(-1) != limits.MemorySoft {
		t.Fatal("launch did not set the runtime's bounds")
	}
	if mask := syscall.Umask(0o077); mask != 0o077 {
		t.Fatalf("launch left the umask %o", mask)
	}
}

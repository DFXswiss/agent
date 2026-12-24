// Command agent-launcher is the one program of the platform on the macOS of a runner device (ADR-2020, rule E-96): it
// starts, stops and deletes Lima VMs on the hub's signed orders and reports their states, the capacity and its health.
//
// Its first act, before it reads its configuration or opens a connection, is the drop from root to the launcher
// account by numeric IDs (L1, L6, D-2020-16). Then it reads its configuration, lowers its own limits (L2, L3,
// D-2020-12), opens its log (L9), reads its key and runs its loop with the watchdog (L7). Every exit is a restart by
// launchd's KeepAlive; the exit code names the reason.
package main

import (
	"context"
	"crypto/x509"
	"fmt"
	"os"
	"syscall"

	"github.com/DFXswiss/agent/launcher/internal/agent"
	"github.com/DFXswiss/agent/launcher/internal/config"
	"github.com/DFXswiss/agent/launcher/internal/hub"
	"github.com/DFXswiss/agent/launcher/internal/identity"
	"github.com/DFXswiss/agent/launcher/internal/images"
	"github.com/DFXswiss/agent/launcher/internal/lima"
	"github.com/DFXswiss/agent/launcher/internal/limits"
	"github.com/DFXswiss/agent/launcher/internal/logs"
	"github.com/DFXswiss/agent/launcher/internal/spawn"
	"github.com/DFXswiss/agent/launcher/internal/watchdog"
)

// version is set by the release build (-X main.version=<year>.<monthday>.<hourminute> of the commit time).
var version = "0.0.0"

// The exit codes; none is 78, the code of launchd's xpcproxy.
const (
	exitIdentity = 71
	exitConfig   = 70
	exitLimits   = 72
	exitLog      = 75
	exitKey      = 76
)

// main drops to the launcher account and runs launch. A failed drop exits exitIdentity at once with the failed step on
// stderr (launchd sends it to /dev/null, the exit code is the device's signal; a person who starts it by hand reads it).
func main() {
	if err := identity.Drop(config.UID, config.GID); err != nil {
		fmt.Fprintf(os.Stderr, "agent-launcher: %v\n", err)
		os.Exit(exitIdentity)
	}
	os.Exit(launch(context.Background(), config.Path, limits.Apply))
}

// launch is main after the drop: the umask, the configuration at path, the limits of the kernel (apply, limits.Apply on
// a device) and of the runtime, then run; its exit code. The tests drive it with a configuration of their own and an
// apply that needs no root.
func launch(ctx context.Context, path string, apply func(limits.Figures) error) int {
	syscall.Umask(0o077)
	cfg, err := config.Load(path)
	if err != nil {
		return exitConfig
	}
	if err := apply(limits.For(cfg.MaxVMs)); err != nil {
		return exitLimits
	}
	limits.Start()
	return run(ctx, cfg, nil)
}

// client is the signed connection to the hub over the pinned roots of ca_file.
func client(cfg config.Config, id config.Identity) (*hub.Client, error) {
	pem, err := config.ReadFile(cfg.CAFile, 1<<20)
	var roots *x509.CertPool
	if err == nil {
		roots, err = hub.Roots(pem)
	}
	if err != nil {
		return nil, err
	}
	return hub.New(cfg.HubURL, id.KeyID, id.Key, id.HubKey, roots)
}

// run wires the launcher after the drop and the limits and runs it until ctx ends or a bound of L3 is crossed; its
// exit code. Before the first round it signals the recorded limactl calls a launcher before it left (lima.Reap; a
// record it cannot settle stays, and the new budget and targets know nothing of it), removes the templates and old
// markers of the run directory (CleanRun) and the partial downloads (images.Clean), and reads the results the log still
// holds back from it (Restore). prepare, when not nil, changes the launcher before it runs (tests).
func run(ctx context.Context, cfg config.Config, prepare func(*agent.Agent)) int {
	ring, err := logs.Open(cfg.Log(), logs.Size)
	if err != nil {
		return exitLog
	}
	defer ring.Close()
	launcher := &agent.Agent{Config: cfg, Log: ring, Version: version}
	launcher.Init()
	launcher.Note("start", map[string]any{"version": version, "pid": os.Getpid()})
	id, err := config.LoadIdentity(cfg.IdentityDir(), cfg.HubURL)
	if err != nil {
		launcher.Note("identity_unreadable", map[string]any{"error": err.Error()})
		return exitKey
	}
	connection, err := client(cfg, id)
	if err != nil {
		launcher.Note("hub_unconfigured", map[string]any{"error": err.Error()})
		return exitConfig
	}
	for _, dir := range []string{cfg.LimaHome(), cfg.Images(), cfg.Run()} {
		if err := os.MkdirAll(dir, 0o700); err != nil {
			launcher.Note("home_unwritable", map[string]any{"error": err.Error()})
			return exitConfig
		}
	}
	taker := watchdog.NewTaker(ring)
	budget := spawn.New(nil)
	runner := &lima.Runner{
		Limactl:    cfg.Limactl,
		Env:        lima.Environment(cfg.LimaHome(), cfg.Home),
		Dir:        cfg.Home,
		Budget:     budget,
		Records:    cfg.Run(),
		OnDeadline: func() { taker.Take("deadline") },
	}
	store := &images.Store{Dir: cfg.Images(), Fetch: connection.Fetch}
	launcher.Note("reaped", map[string]any{"groups": lima.Reap(cfg.Run()), "files": launcher.CleanRun()})
	store.Clean()
	launcher.Note("restored", map[string]any{"results": launcher.Restore()})
	launcher.DeviceID, launcher.HubKey, launcher.Hub = id.DeviceID, id.HubKey, connection
	launcher.Lima, launcher.Images, launcher.Evidence = runner, store, taker
	launcher.Watchdog = watchdog.New(taker.Take)
	launcher.Measure = agent.NewMeter(cfg.LimaHome(), uint32(config.UID), budget, runner, taker).Measure
	if prepare != nil {
		prepare(launcher)
	}
	if err := launcher.Run(ctx); err != nil {
		return agent.ExitLimits
	}
	return 0
}

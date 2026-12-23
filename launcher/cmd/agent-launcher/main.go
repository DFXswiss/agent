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
	"io"
	"os"
	"syscall"
	"time"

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

func main() {
	if err := identity.Drop(config.UID, config.GID); err != nil {
		os.Exit(exitIdentity)
	}
	syscall.Umask(0o077)
	cfg, err := config.Load(config.Path)
	if err != nil {
		os.Exit(exitConfig)
	}
	if err := limits.Apply(limits.For(cfg.MaxVMs)); err != nil {
		os.Exit(exitLimits)
	}
	limits.Start()
	os.Exit(run(cfg))
}

func run(cfg config.Config) int {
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
	var roots *x509.CertPool
	if cfg.CAFile != "" {
		pem, err := config.ReadFile(cfg.CAFile, 1<<20)
		if err == nil {
			roots, err = hub.Roots(pem)
		}
		if err != nil {
			launcher.Note("ca_unreadable", map[string]any{"error": err.Error()})
			return exitConfig
		}
	}
	client, err := hub.New(cfg.HubURL, id.KeyID, id.Key, id.HubKey, roots)
	if err != nil {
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
		OnDeadline: func() { taker.Take("deadline") },
	}
	store := &images.Store{
		Dir: cfg.Images(),
		Download: func(ctx context.Context, sha string, out io.Writer, limit int64, timeout time.Duration) (int64, error) {
			return client.Download(ctx, agent.ImagesTarget+sha, out, limit, timeout)
		},
	}
	store.Clean()
	launcher.DeviceID, launcher.HubKey, launcher.Hub = id.DeviceID, id.HubKey, client
	launcher.Lima, launcher.Images, launcher.Evidence = runner, store, taker
	launcher.Watchdog = watchdog.New(taker.Take)
	launcher.Measure = agent.NewMeter(cfg.LimaHome(), uint32(config.UID), budget, runner, taker).Measure
	if err := launcher.Run(context.Background()); err != nil {
		return agent.ExitLimits
	}
	return 0
}

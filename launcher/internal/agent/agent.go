// Package agent is the launcher's loop (ADR-2020 sections 3 and 4): it reports to the hub every period (15 s, E-71)
// and after every order, fetches the orders the hub has for the device, carries out at most four at a time and posts
// each result by the order's ID. It decides nothing (E-76): it does not choose, queue, retry, time out a VM by its own
// rule, clean up by its own rule or stop a VM because the hub is unreachable; while the hub is unreachable it keeps
// its VMs as they are and keeps trying to report.
//
// The main loop only beats (L7) and checks the bounds of L3; the round with the hub runs beside it, one at a time,
// each call with its deadline (L4). A round that outlives RoundLimit stops the beat, so the watchdog ends the process.
package agent

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"sync"
	"time"

	"github.com/DFXswiss/agent/launcher/internal/config"
	"github.com/DFXswiss/agent/launcher/internal/images"
	"github.com/DFXswiss/agent/launcher/internal/lima"
	"github.com/DFXswiss/agent/launcher/internal/limits"
	"github.com/DFXswiss/agent/launcher/internal/logs"
	"github.com/DFXswiss/agent/launcher/internal/orders"
	"github.com/DFXswiss/agent/launcher/internal/report"
	"github.com/DFXswiss/agent/launcher/internal/state"
	"github.com/DFXswiss/agent/launcher/internal/watchdog"
)

const (
	// Period is the report period until the hub names one (report_s, E-71).
	Period = 15 * time.Second
	// RoundLimit is the longest a round with the hub may take: its calls each have their deadline, so a round beyond
	// it is a defect, and the beat stops.
	RoundLimit = 4 * time.Minute
	// OrderDeadline bounds one order with all its steps: the hub ends a queued order `expired` 900 s after its
	// expires_at (agent_hub.launcher.orders.RESULT_GRACE_S), so a result always arrives before that.
	OrderDeadline = 840 * time.Second
	// Step deadlines of one order (L4).
	FetchDeadline  = 480 * time.Second
	CreateDeadline = 180 * time.Second
	StartDeadline  = 300 * time.Second
	StopDeadline   = 180 * time.Second
	DeleteDeadline = 120 * time.Second
	// MaxRunning is the bound of orders at once (the report's running, L2).
	MaxRunning = 4
	// Remembered is how many recent results are kept in memory to answer a repeated order with the recorded result.
	Remembered = 256
	// ResultSchema is the version of a result.
	ResultSchema = "launcher-result/v1"
	// The routes of ML-03 and the image route of ML-05.
	ReportTarget = "/v1/device/launcher/report"
	OrdersTarget = "/v1/device/launcher/orders"
	ImagesTarget = "/v1/device/launcher/images/"
	// ExitLimits is the exit above a bound of L3.
	ExitLimits = 74
)

// Caller is the signed connection to the hub (hub.Client).
type Caller interface {
	Call(ctx context.Context, method, target string, body any, into any) error
}

// Result is the body of POST /v1/device/launcher/orders/{id}/result.
type Result struct {
	Schema  string        `json:"schema"`
	Outcome string        `json:"outcome"`
	Fault   *orders.Fault `json:"fault"`
	Tail    *string       `json:"tail"`
}

func done() Result { return Result{Schema: ResultSchema, Outcome: "done"} }

func failed(fault orders.Fault, tail *string) Result {
	return Result{Schema: ResultSchema, Outcome: "failed", Fault: &fault, Tail: tail}
}

// Agent is the launcher at run time.
type Agent struct {
	Config   config.Config
	DeviceID string
	HubKey   []byte
	Hub      Caller
	Lima     *lima.Runner
	Images   *images.Store
	Log      *logs.Ring
	Evidence *watchdog.Taker
	Watchdog *watchdog.Watchdog
	// Measure is the capacity and health of the report (Meter.Measure).
	Measure func() (report.Capacity, report.Health)
	Version string
	Now     func() time.Time

	started time.Time
	period  time.Duration
	kick    chan struct{}

	mu       sync.Mutex
	running  map[string]string // order ID -> target
	busy     map[string]bool   // target -> an order runs on it
	outbox   map[string]Result // results not yet accepted by the hub
	recorded map[string]Result // recent results by order ID
	order    []string          // the IDs of recorded, oldest first

	roundStarted time.Time
	inRound      bool
}

// Init prepares the maps; New callers set the fields first.
func (a *Agent) Init() {
	if a.Now == nil {
		a.Now = time.Now
	}
	a.started = a.Now()
	a.period = Period
	a.kick = make(chan struct{}, 1)
	a.running, a.busy = map[string]string{}, map[string]bool{}
	a.outbox, a.recorded = map[string]Result{}, map[string]Result{}
}

// Note writes one record into the log.
func (a *Agent) Note(event string, fields map[string]any) {
	if a.Log == nil {
		return
	}
	record := map[string]any{"at": a.Now().UTC().Format(orders.TimeLayout), "event": event}
	for key, value := range fields {
		record[key] = value
	}
	line, err := json.Marshal(record)
	if err == nil {
		_ = a.Log.Write(line)
	}
}

// Kick asks for a report now (after an order).
func (a *Agent) Kick() {
	select {
	case a.kick <- struct{}{}:
	default:
	}
}

// Run is the main loop until ctx ends or a bound of L3 is crossed.
func (a *Agent) Run(ctx context.Context) error {
	if a.Watchdog != nil {
		go a.Watchdog.Run(ctx)
	}
	beat := time.NewTicker(time.Second)
	defer beat.Stop()
	next := a.Now()
	for {
		a.mu.Lock()
		stuck := a.inRound && a.Now().Sub(a.roundStarted) > RoundLimit
		a.mu.Unlock()
		if a.Watchdog != nil && !stuck {
			a.Watchdog.Beat()
		}
		if err := limits.Check(limits.Measure(), limits.MemoryExit, limits.Threads); err != nil {
			a.Note("limits", map[string]any{"error": err.Error()})
			return err
		}
		if !a.Now().Before(next) && a.startRound(ctx) {
			next = a.Now().Add(a.currentPeriod())
		}
		select {
		case <-ctx.Done():
			return nil
		case <-beat.C:
		case <-a.kick:
			next = a.Now()
		}
	}
}

func (a *Agent) currentPeriod() time.Duration {
	a.mu.Lock()
	defer a.mu.Unlock()
	return a.period
}

// startRound starts one round beside the loop unless one runs.
func (a *Agent) startRound(ctx context.Context) bool {
	a.mu.Lock()
	if a.inRound {
		a.mu.Unlock()
		return false
	}
	a.inRound, a.roundStarted = true, a.Now()
	a.mu.Unlock()
	go func() {
		defer func() {
			a.mu.Lock()
			a.inRound = false
			a.mu.Unlock()
		}()
		a.Round(ctx)
	}()
	return true
}

// Round posts the waiting results, sends the report and, when the hub has orders, fetches and begins them.
func (a *Agent) Round(ctx context.Context) {
	a.postResults(ctx)
	var answer struct {
		OpenOrders int `json:"open_orders"`
	}
	if err := a.Hub.Call(ctx, "POST", ReportTarget, a.Report(), &answer); err != nil {
		a.Note("report_failed", map[string]any{"error": err.Error()})
		return
	}
	a.Note("reported", map[string]any{"open_orders": answer.OpenOrders})
	if answer.OpenOrders > 0 {
		a.fetch(ctx)
	}
}

// Report is the report now.
func (a *Agent) Report() report.Report {
	instances, _ := state.Instances(a.Config.LimaHome())
	held, _ := state.Images(a.Config.Images())
	capacity, health := a.Measure()
	a.mu.Lock()
	running := make([]string, 0, len(a.running))
	for id := range a.running {
		running = append(running, id)
	}
	a.mu.Unlock()
	var evidence *watchdog.Evidence
	if a.Evidence != nil {
		evidence = a.Evidence.Pending()
	}
	return report.Build(a.Version, a.started, a.Now(), instances, held, capacity, health, running, evidence)
}

func (a *Agent) postResults(ctx context.Context) {
	a.mu.Lock()
	waiting := make(map[string]Result, len(a.outbox))
	for id, result := range a.outbox {
		waiting[id] = result
	}
	a.mu.Unlock()
	for id, result := range waiting {
		var answer struct {
			State string `json:"state"`
		}
		err := a.Hub.Call(ctx, "POST", OrdersTarget+"/"+id+"/result", result, &answer)
		var refusal interface{ Error() string }
		if err != nil && !isRefusal(err) {
			a.Note("result_unsent", map[string]any{"order_id": id, "error": err.Error()})
			continue
		}
		refusal = err
		a.mu.Lock()
		delete(a.outbox, id)
		a.mu.Unlock()
		fields := map[string]any{"order_id": id, "state": answer.State}
		if refusal != nil {
			fields["refused"] = refusal.Error()
		}
		a.Note("result_sent", fields)
	}
}

// refused is implemented by hub.Refusal: a signed refusal of the hub, which a repeat would not change.
type refused interface{ Refused() bool }

func isRefusal(err error) bool {
	var r refused
	return errors.As(err, &r) && r.Refused()
}

func (a *Agent) fetch(ctx context.Context) {
	var answer struct {
		Orders  []json.RawMessage `json:"orders"`
		ReportS int               `json:"report_s"`
	}
	if err := a.Hub.Call(ctx, "GET", OrdersTarget, nil, &answer); err != nil {
		a.Note("orders_failed", map[string]any{"error": err.Error()})
		return
	}
	if answer.ReportS >= 5 && answer.ReportS <= 300 {
		a.mu.Lock()
		a.period = time.Duration(answer.ReportS) * time.Second
		a.mu.Unlock()
	}
	for _, raw := range answer.Orders {
		a.take(ctx, raw)
	}
}

// record keeps the result of an order and queues it for the hub.
func (a *Agent) record(id string, result Result) {
	a.mu.Lock()
	if _, known := a.recorded[id]; !known {
		a.order = append(a.order, id)
		if len(a.order) > Remembered {
			delete(a.recorded, a.order[0])
			a.order = a.order[1:]
		}
	}
	a.recorded[id] = result
	a.outbox[id] = result
	a.mu.Unlock()
	fields := map[string]any{"order_id": id, "outcome": result.Outcome}
	if result.Fault != nil {
		fields["fault"] = string(*result.Fault)
	}
	a.Note("order_ended", fields)
	a.Kick()
}

// take checks one order and begins it when it may run now.
func (a *Agent) take(ctx context.Context, raw json.RawMessage) {
	id := orders.ID(raw)
	if id == "" {
		a.Note("order_unreadable", nil)
		return
	}
	a.mu.Lock()
	_, runs := a.running[id]
	previous, known := a.recorded[id]
	a.mu.Unlock()
	if runs {
		return
	}
	if known {
		// a repeated order returns the recorded result (section 4)
		a.record(id, previous)
		return
	}
	order, fault := orders.Parse(raw, a.DeviceID, a.HubKey, a.Now())
	if fault != "" {
		a.record(id, failed(fault, nil))
		return
	}
	a.mu.Lock()
	if len(a.running) >= MaxRunning || a.busy[order.Target()] {
		// it stays queued at the hub and comes again with the next fetch
		a.mu.Unlock()
		return
	}
	a.running[id] = order.Target()
	a.busy[order.Target()] = true
	a.mu.Unlock()
	a.Note("order_begun", map[string]any{"order_id": id, "kind": order.Kind, "target": order.Target()})
	go func() {
		result := a.Execute(context.WithoutCancel(ctx), order)
		a.mu.Lock()
		delete(a.running, id)
		delete(a.busy, order.Target())
		a.mu.Unlock()
		a.record(id, result)
	}()
}

// Execute carries out one checked order within OrderDeadline.
func (a *Agent) Execute(ctx context.Context, order *orders.Order) Result {
	ctx, cancel := context.WithTimeout(ctx, OrderDeadline)
	defer cancel()
	switch {
	case order.Start != nil:
		return a.start(ctx, order)
	case order.Kind == "stop":
		return a.stop(ctx, order.VMID)
	case order.VMID != "":
		return a.deleteVM(ctx, order.VMID)
	}
	return a.deleteImage(order.ImageSHA256)
}

// step is the deadline of a step: its own, or what is left of the order's.
func step(ctx context.Context, limit time.Duration) time.Duration {
	if deadline, ok := ctx.Deadline(); ok && time.Until(deadline) < limit {
		return time.Until(deadline)
	}
	return limit
}

func limaResult(text string, err error) Result {
	switch {
	case err == nil:
		return done()
	case errors.Is(err, lima.ErrBudget):
		return failed(orders.Budget, nil)
	case errors.Is(err, lima.ErrDeadline):
		return failed(orders.Deadline, lima.TailOf(err, text))
	}
	return failed(orders.Limactl, lima.TailOf(err, text))
}

func (a *Agent) instanceDir(vm string) string { return filepath.Join(a.Config.LimaHome(), vm) }

func (a *Agent) start(ctx context.Context, order *orders.Order) Result {
	spec := order.Start
	dir := a.instanceDir(spec.VMID)
	if _, err := os.Lstat(dir); err == nil {
		instance := state.ReadInstance(dir, spec.VMID)
		if instance.Order != order.ID {
			return failed(orders.Exists, nil)
		}
		// the same start order after a restart: what is missing of it
		if instance.State == state.Running {
			return done()
		}
		return limaResult(a.Lima.Run(ctx, step(ctx, StartDeadline), "--tty=false", "start", spec.VMID))
	}
	path, err := a.Images.Ensure(ctx, spec.Image.SHA256, spec.Image.Size, step(ctx, FetchDeadline))
	switch {
	case errors.Is(err, images.ErrDisk):
		return failed(orders.Disk, nil)
	case errors.Is(err, images.ErrDigest):
		return failed(orders.ImageDigest, nil)
	case err != nil && errors.Is(ctx.Err(), context.DeadlineExceeded):
		return failed(orders.Deadline, nil)
	case err != nil:
		return failed(orders.ImageFetch, nil)
	}
	yaml, err := lima.Template(lima.Spec{
		VMID: spec.VMID, ImagePath: path, ImageSHA256: spec.Image.SHA256, CPUs: spec.CPUs,
		MemoryMiB: spec.MemoryMiB, DiskGiB: spec.DiskGiB, Network: a.Config.Network, Boot: spec.Boot,
	})
	if err != nil {
		return failed(orders.Schema, nil)
	}
	template := filepath.Join(a.Config.Run(), spec.VMID+".yaml")
	if err := os.WriteFile(template, yaml, 0o600); err != nil {
		return failed(orders.Disk, nil)
	}
	text, err := a.Lima.Run(ctx, step(ctx, CreateDeadline), "--tty=false", "create", "--name="+spec.VMID, template)
	_ = os.Remove(template)
	if err != nil {
		return limaResult(text, err)
	}
	if err := os.WriteFile(filepath.Join(dir, state.OrderFile), []byte(order.ID+"\n"), 0o600); err != nil {
		return failed(orders.Disk, nil)
	}
	return limaResult(a.Lima.Run(ctx, step(ctx, StartDeadline), "--tty=false", "start", spec.VMID))
}

func (a *Agent) stop(ctx context.Context, vm string) Result {
	dir := a.instanceDir(vm)
	if _, err := os.Lstat(dir); err != nil {
		return failed(orders.NotFound, nil)
	}
	if state.ReadInstance(dir, vm).State == state.Stopped {
		return done()
	}
	return limaResult(a.Lima.Run(ctx, step(ctx, StopDeadline), "--tty=false", "stop", vm))
}

func (a *Agent) deleteVM(ctx context.Context, vm string) Result {
	if _, err := os.Lstat(a.instanceDir(vm)); err != nil {
		return failed(orders.NotFound, nil)
	}
	return limaResult(a.Lima.Run(ctx, step(ctx, DeleteDeadline), "--tty=false", "delete", "--force", vm))
}

func (a *Agent) deleteImage(sha string) Result {
	err := a.Images.Delete(sha)
	switch {
	case err == nil:
		return done()
	case errors.Is(err, images.ErrNotFound):
		return failed(orders.NotFound, nil)
	}
	return failed(orders.Disk, nil)
}

// Running is the IDs of the orders carried out now (tests).
func (a *Agent) Running() int {
	a.mu.Lock()
	defer a.mu.Unlock()
	return len(a.running)
}

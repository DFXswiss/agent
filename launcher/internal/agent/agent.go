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
	"slices"
	"sort"
	"strings"
	"sync"
	"time"

	"github.com/DFXswiss/agent/launcher/internal/config"
	"github.com/DFXswiss/agent/launcher/internal/hub"
	"github.com/DFXswiss/agent/launcher/internal/images"
	"github.com/DFXswiss/agent/launcher/internal/lima"
	"github.com/DFXswiss/agent/launcher/internal/limits"
	"github.com/DFXswiss/agent/launcher/internal/logs"
	"github.com/DFXswiss/agent/launcher/internal/orders"
	"github.com/DFXswiss/agent/launcher/internal/report"
	"github.com/DFXswiss/agent/launcher/internal/state"
	"github.com/DFXswiss/agent/launcher/internal/watchdog"
	"github.com/DFXswiss/agent/launcher/internal/whole"
)

const (
	// Period is the report period (E-71), the one report_s the orders contract allows (`const` 15).
	Period = 15 * time.Second
	// RoundLimit is the longest a round with the hub may take: its calls each have their deadline, so a round beyond
	// it is a defect, and the beat stops.
	RoundLimit = 4 * time.Minute
	// OrderDeadline bounds one order with all its steps: the hub ends a queued order `expired` RESULT_GRACE_S after its
	// expires_at (agent_hub.launcher.orders), so a result always arrives before that.
	OrderDeadline = 840 * time.Second
	// Step deadlines of one order (L4).
	FetchDeadline  = 480 * time.Second
	CreateDeadline = 180 * time.Second
	StartDeadline  = 300 * time.Second
	StopDeadline   = 180 * time.Second
	DeleteDeadline = 120 * time.Second
	// MaxRunning is the bound of orders at once (the report's running, L2).
	MaxRunning = 4
	// OpenOrdersMax is the bound of the hub's queue of a device: the largest `open_orders` of a report answer and the
	// most orders one orders answer holds (contracts/api device-launcher-report.response.json and
	// device-launcher-orders.response.json, the hub's QUEUE_MAX). An answer beyond it is out of its contract. It also
	// bounds the outstanding results, those that wait for the hub and those of the orders that run: an order beyond
	// it is not taken, stays queued at the hub and is noted (order_held), so no result is ever dropped for room.
	OpenOrdersMax = 32
	// Remembered is how many recent results are kept in memory to answer a repeated order with the recorded result.
	Remembered = 256
	// ResultSchema is the version of a result.
	ResultSchema = "launcher-result/v1"
	// The routes of ML-03; the hub serves no image.
	ReportTarget = "/v1/device/launcher/report"
	OrdersTarget = "/v1/device/launcher/orders"
	// ExitLimits is the exit above a bound of L3.
	ExitLimits = 74
	// CallDeadline is the deadline of one call to the hub (hub.RequestTimeout).
	CallDeadline = hub.RequestTimeout
	// MaxResultsPerRound bounds the results one round posts, so the deadlines of its calls - the report, the fetch
	// of the orders and the results - sum to less than RoundLimit with one call to spare: a hub that stalls every call
	// never makes a round outlive it, and the watchdog never ends the launcher for it. The rest waits for the next
	// round.
	MaxResultsPerRound = int(RoundLimit/CallDeadline) - 3
	// orderMarker is the suffix of the file in the run directory that names the start order of a VM before its create
	// (the instance directory exists only once limactl create made it).
	orderMarker = ".order"
	// deleteSuffix is the suffix of the file in the run directory that names a delete order and its target before the
	// removal (`<vm>.delete`, `image-<sha>.delete`): a restart between the removal and the record of the result answers
	// the re-delivered order `done` instead of `not_found`.
	deleteSuffix = ".delete"
	// maxMarker bounds the read of a marker (whole.Read): an order ID with its line end takes far less, so a larger
	// file, a link or a special file is no marker of the launcher's.
	maxMarker = 64
	// MarkerAge is the age beyond which a marker is removed at the start (CleanRun): the hub hands an order out for
	// ORDER_TTL and the order runs at most OrderDeadline, so no order of an older marker comes again.
	MarkerAge = 30 * time.Minute
	// RoundFloor is the least time between the starts of two rounds, whatever asks for one: a round follows the
	// previous one at once only after an order ended (Kick), else at the report period, and never sooner than this.
	RoundFloor = time.Second
	// noAddress is the image address of every start: this revision's contract names none (#2231 adds it).
	noAddress = ""
)

// ResultStates are the states the hub answers to a result (contracts/api device-launcher-result.response.json): only
// such an answer shows that the hub holds the result.
var ResultStates = []string{"done", "failed", "expired"}

// ResultFinal are the codes of a signed refusal of a result, with the status ResultFinalStatus, that show the hub will
// never hold it: agent_hub.launcher.orders.record_result refuses only an order it does not know for the device
// (`not_found`, 404). Every other refusal - a nonce the hub saw, a key it does not know yet, a refusal of a later hub -
// shows nothing about the result, so the result waits for a later round. test_order_vectors ties both to the hub.
var ResultFinal = []string{"not_found"}

// ResultFinalStatus is the status of the codes of ResultFinal (agent_hub.errors.ERROR_STATUSES).
const ResultFinalStatus = 404

// writeWhole is whole.Write: a file of the launcher's own - a marker, the order ID beside an instance, a template with
// a VM's boot data (D-2020-9) - is replaced whole through a temporary file beside it or not at all, so a crash or a
// failed write never leaves a partial one and keeps the previous complete one; the tests replace it to reach a write
// that failed.
var writeWhole = whole.Write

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

	// deferred marks an order that did not begin (notBegun); it is never posted.
	deferred bool
	// settled is, for an order whose limactl call left a group not confirmed gone (lima.Unsettled), the channel closed
	// once it is: until then the order's target stays unavailable (end, unhold). It is never posted.
	settled <-chan struct{}
}

func done() Result { return Result{Schema: ResultSchema, Outcome: "done"} }

// notBegun is the answer of an order whose first limactl call the spawn budget refused (4 calls at once or 60 in a
// minute): the order did not begin, so it gets no result - the hub ends a queued order with its first result for good
// (agent_hub.launcher.orders.record_result) - and stays queued at the hub, which hands it out again until its
// expires_at; a later round takes it (putBack). Only a call the budget refuses after the order's first call ran fails
// the order `budget`.
func notBegun() Result { return Result{deferred: true} }

// failed is the result of an order that failed with fault. It is the one place every tail of a result passes, also one
// restored after a restart: lima.Tail gives it the contract's form (1 to lima.TailMax characters of valid UTF-8 without
// NUL, or null).
func failed(fault orders.Fault, tail *string) Result {
	if tail != nil {
		tail = lima.Tail(*tail)
	}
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
	// Bounds checks the bounds of L3 every beat (nil: Within, the launcher's own memory and threads).
	Bounds  func() error
	Version string
	Now     func() time.Time

	started time.Time
	period  time.Duration
	kick    chan struct{}

	// queue keeps the log's records of the outbox in the order of its changes: every change of the outbox is made with
	// its record under queue, which is taken before mu, so a restart replays the outbox as it was (Restore)
	queue    sync.Mutex
	mu       sync.Mutex
	running  map[string]string // order ID -> target
	busy     map[string]bool   // target -> an order runs on it, or a call of an ended one may still run (held)
	held     map[string]<-chan struct{}
	outbox   map[string]queued // results not yet accepted by the hub
	queuedAt uint64            // the place of the newest result of outbox
	recorded map[string]Result // recent results by order ID
	order    []string          // the IDs of recorded, oldest first

	roundStarted time.Time
	inRound      bool

	// pausedUntil is the end of the pause the hub's last Retry-After asked for: no round starts before it
	pausedUntil time.Time
}

// Init prepares the maps; New callers set the fields first.
func (a *Agent) Init() {
	if a.Now == nil {
		a.Now = time.Now
	}
	a.started = a.Now()
	a.period = Period
	a.kick = make(chan struct{}, 1)
	a.running, a.busy, a.held = map[string]string{}, map[string]bool{}, map[string]<-chan struct{}{}
	a.outbox, a.recorded = map[string]queued{}, map[string]Result{}
}

// queued is a result waiting for the hub with its place: the outbox is sent in the order the results entered it, so
// a result that waits is never passed by results that enter after it (MaxResultsPerRound).
type queued struct {
	result Result
	place  uint64
}

// enqueue puts the result of id behind the waiting ones; a result of id that waits already keeps its place. The
// caller holds a.mu.
func (a *Agent) enqueue(id string, result Result) {
	if waiting, ok := a.outbox[id]; ok {
		waiting.result = result
		a.outbox[id] = waiting
		return
	}
	a.queuedAt++
	a.outbox[id] = queued{result: result, place: a.queuedAt}
}

// The records of the outbox in the log, each written with its change under a.queue: `order_ended` (an order ended;
// its result enters the outbox), `result_queued` (a repeated order's recorded result enters it again),
// `result_requeued` (a waiting result goes behind the others) and `result_sent` (the hub holds the result, or never
// will). The first three carry the whole result.
const (
	endedEvent    = "order_ended"
	queuedEvent   = "result_queued"
	requeuedEvent = "result_requeued"
	sentEvent     = "result_sent"
)

// resultFields are the fields of a record that carries the result of id: its outcome, fault and tail, so a restart
// that still finds the record sends the same result (Restore).
func resultFields(id string, result Result) map[string]any {
	fields := map[string]any{"order_id": id, "outcome": result.Outcome}
	if result.Fault != nil {
		fields["fault"] = string(*result.Fault)
	}
	if result.Tail != nil {
		fields["tail"] = *result.Tail
	}
	return fields
}

// Restore reads the outbox and the recent results back from the log (L9, the only state of the launcher's own besides
// its key and configuration, L5). It replays the records of the outbox in the log's order, which is the order of the
// outbox's changes (a.queue): `order_ended` and `result_queued` put the result behind the waiting ones (one that waits
// keeps its place), `result_requeued` puts it behind the others - also when the log no longer holds how it entered, as
// each of these records carries the whole result - and `result_sent` ends its wait. So every result whose record the
// log still holds waits again in the same order, and the bound of OpenOrdersMax holds on (take admits no order beyond
// it); the hub hands out no order whose expires_at has passed and would end it `expired` otherwise. The log is a ring
// (L9) and the only copy: a result whose records the ring overwrote while it waited - a failed report or post writes no
// new copy - is not restored (an open point before any device is activated). A re-delivered order answers its
// recorded result - also a delete, whose instance directory is gone - instead of being carried out again; starts and
// stops find what they did in the instance directories as well (Execute). It returns the results of the `order_ended`
// records it restored.
func (a *Agent) Restore() int {
	if a.Log == nil {
		return 0
	}
	records, _ := a.Log.Records()
	restored := 0
	a.mu.Lock()
	defer a.mu.Unlock()
	for _, line := range records {
		var record struct {
			Event   string  `json:"event"`
			OrderID string  `json:"order_id"`
			Outcome string  `json:"outcome"`
			Fault   string  `json:"fault"`
			Tail    *string `json:"tail"`
		}
		if json.Unmarshal(line, &record) != nil || !orders.ValidID(record.OrderID) {
			continue
		}
		if record.Event == sentEvent {
			delete(a.outbox, record.OrderID)
			continue
		}
		if record.Event != endedEvent && record.Event != queuedEvent && record.Event != requeuedEvent {
			continue
		}
		result, ok := restoredResult(record.Outcome, record.Fault, record.Tail)
		if !ok {
			continue
		}
		a.keep(record.OrderID, result)
		if record.Event == requeuedEvent {
			delete(a.outbox, record.OrderID)
		}
		a.enqueue(record.OrderID, result)
		if record.Event == endedEvent {
			restored++
		}
	}
	return restored
}

// restoredResult is the result of an `order_ended` record, the same the order ended with (end): its outcome, fault and
// tail, the tail in the contract's form (failed: a record written before that form, or damaged since, is given it and
// never dropped); false for one of no closed outcome or fault, or a `done` with a tail.
func restoredResult(outcome, fault string, tail *string) (Result, bool) {
	switch outcome {
	case "done":
		return done(), tail == nil
	case "failed":
		result := failed(orders.Fault(fault), tail)
		return result, knownFault(result.Fault)
	}
	return Result{}, false
}

func knownFault(fault *orders.Fault) bool {
	for _, known := range orders.Faults {
		if *fault == known {
			return true
		}
	}
	return false
}

// CleanRun clears the run directory at the start, before Restore and the first round: every template of a create
// (`<vm>.yaml`, which holds a VM's boot data and its enrollment code, D-2020-9) that a launcher ended during its create
// left goes, and so does every marker of a start or a delete older than MarkerAge, by when the hub hands that order out
// no more; a younger marker stays for the restart path of its order. The temporary files of a replacement a launcher
// ended during (writeWhole) go as well, in the run directory and beside every instance, where the previous complete
// file stays. It returns the files it removed.
func (a *Agent) CleanRun() int {
	removed := whole.Clean(a.Config.Run())
	instances, _ := os.ReadDir(a.Config.LimaHome())
	for _, instance := range instances {
		if instance.IsDir() {
			removed += whole.Clean(filepath.Join(a.Config.LimaHome(), instance.Name()))
		}
	}
	entries, _ := os.ReadDir(a.Config.Run())
	for _, entry := range entries {
		path := filepath.Join(a.Config.Run(), entry.Name())
		info, err := entry.Info()
		marker := strings.HasSuffix(entry.Name(), orderMarker) || strings.HasSuffix(entry.Name(), deleteSuffix)
		stale := marker && err == nil && a.Now().Sub(info.ModTime()) > MarkerAge
		if (strings.HasSuffix(entry.Name(), ".yaml") || stale) && os.Remove(path) == nil {
			removed++
		}
	}
	return removed
}

// remember keeps a result for a repeated order, the newest Remembered of them.
func (a *Agent) remember(id string, result Result) {
	a.mu.Lock()
	defer a.mu.Unlock()
	a.keep(id, result)
}

// keep is remember for a caller that holds a.mu.
func (a *Agent) keep(id string, result Result) {
	if _, known := a.recorded[id]; !known {
		a.order = append(a.order, id)
		if len(a.order) > Remembered {
			delete(a.recorded, a.order[0])
			a.order = a.order[1:]
		}
	}
	a.recorded[id] = result
}

// Note writes one record into the log; its error is the log's (nil without a log). Only a caller that removes something
// once the record is written (end) needs it.
func (a *Agent) Note(event string, fields map[string]any) error {
	if a.Log == nil {
		return nil
	}
	record := map[string]any{"at": a.Now().UTC().Format(orders.TimeLayout), "event": event}
	for key, value := range fields {
		record[key] = value
	}
	line, err := json.Marshal(record)
	if err != nil {
		return err
	}
	return a.Log.Write(line)
}

// Kick asks for a report now (after an order).
func (a *Agent) Kick() {
	select {
	case a.kick <- struct{}{}:
	default:
	}
}

// Within checks the launcher's own memory and threads against the bounds of L3.
func Within() error { return limits.Check(limits.Measure(), limits.MemoryExit, limits.Threads) }

func (a *Agent) bounds() error {
	if a.Bounds != nil {
		return a.Bounds()
	}
	return Within()
}

// Run is the main loop until ctx ends or a bound of L3 is crossed.
func (a *Agent) Run(ctx context.Context) error {
	// the watchdog and the rounds end with the loop, also when a crossed bound ends it
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()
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
		if err := a.bounds(); err != nil {
			a.Note("limits", map[string]any{"error": err.Error()})
			return err
		}
		if a.due(next) && a.startRound(ctx) {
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

// due is whether a round may start now: its time came (the period passed, or an order ended and kicked), the last
// round started at least RoundFloor ago and the pause the hub asked for (pace) is over. A kick within the floor or the
// pause is not lost: next stays due, and the round starts at a later beat.
func (a *Agent) due(next time.Time) bool {
	now := a.Now()
	a.mu.Lock()
	defer a.mu.Unlock()
	return !now.Before(next) && (a.roundStarted.IsZero() || now.Sub(a.roundStarted) >= RoundFloor) &&
		!now.Before(a.pausedUntil)
}

// pace keeps the pause a refusal of the hub asks for with its Retry-After (429 rate_limited, 503 unavailable), as
// the runner's client does: no round starts before it ends, and the log names it.
func (a *Agent) pace(err error, target string) {
	var refusal *hub.Refusal
	if !errors.As(err, &refusal) || refusal.RetryAfter <= 0 {
		return
	}
	a.mu.Lock()
	a.pausedUntil = a.Now().Add(refusal.RetryAfter)
	a.mu.Unlock()
	a.Note("hub_paced", map[string]any{"target": target, "status": refusal.Status,
		"seconds": int64(refusal.RetryAfter / time.Second)})
}

// answerInvalid notes an answer of the hub that misses a field its contract requires or holds one out of it; the
// launcher goes on without it and the log names it.
func (a *Agent) answerInvalid(target, field string, value any) {
	a.Note("answer_invalid", map[string]any{"target": target, "field": field, "value": value})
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

// Round sends the report first, then at most MaxResultsPerRound waiting results and, when the hub has orders, fetches
// and begins them; a call that fails for the connection ends the round (the next one tries again), so a stalling hub
// costs one call's deadline per round and never more than RoundLimit. A refusal with a Retry-After pauses the rounds
// (pace). An answer other than exactly {"open_orders": n} with n of 0 to OpenOrdersMax (openOrders) is noted
// (answer_invalid), decides nothing - the pending snapshot stays pending - and the orders are fetched, so the orders
// route decides.
func (a *Agent) Round(ctx context.Context) {
	var answer json.RawMessage
	rep := a.Report()
	if err := a.Hub.Call(ctx, "POST", ReportTarget, rep, &answer); err != nil {
		// the snapshot of the report stays pending for the next one
		a.Note("report_failed", map[string]any{"error": err.Error()})
		a.pace(err, ReportTarget)
		return
	}
	open, valid := a.openOrders(answer)
	if valid {
		// only an answer of its contract shows that the hub accepted the report: the snapshot stays pending otherwise
		if a.Evidence != nil {
			a.Evidence.Acknowledge(rep.Evidence)
		}
		a.Note("reported", map[string]any{"open_orders": open})
	}
	if !a.postResults(ctx) {
		return
	}
	if !valid || open > 0 {
		a.fetch(ctx)
	}
}

// openOrders reads the answer to a report: exactly one object with the one member `open_orders`, a whole number of 0
// to OpenOrdersMax, and nothing after it (hub.Fields). Any other answer is noted (answer_invalid: the field `answer`
// for another shape, `open_orders` for a missing or other value) and is false.
func (a *Agent) openOrders(answer json.RawMessage) (int64, bool) {
	fields, ok := hub.Fields(answer, "open_orders")
	if !ok {
		a.answerInvalid(ReportTarget, "answer", nil)
		return 0, false
	}
	value, given := fields["open_orders"]
	var open *int64
	switch {
	case !given:
		a.answerInvalid(ReportTarget, "open_orders", nil)
	case json.Unmarshal(value, &open) != nil || open == nil || *open < 0 || *open > OpenOrdersMax:
		a.answerInvalid(ReportTarget, "open_orders", value)
	default:
		return *open, true
	}
	return 0, false
}

// resultState reads the answer to a result: exactly one object with the one member `state`, one of ResultStates, and
// nothing after it (hub.Fields). Any other answer does not show that the hub holds the result: it is noted
// (answer_invalid: the field `answer` for another shape, `state` for a missing or other value) and is false.
func (a *Agent) resultState(target string, answer json.RawMessage) (string, bool) {
	fields, ok := hub.Fields(answer, "state")
	if !ok {
		a.answerInvalid(target, "answer", nil)
		return "", false
	}
	value, given := fields["state"]
	var state *string
	switch {
	case !given:
		a.answerInvalid(target, "state", nil)
	case json.Unmarshal(value, &state) != nil || state == nil || !slices.Contains(ResultStates, *state):
		a.answerInvalid(target, "state", value)
	default:
		return *state, true
	}
	return "", false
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

// postResults posts at most MaxResultsPerRound waiting results, the longest waiting first, so no result is passed for
// good by results that enter later; false when a call failed for the connection (the round ends, the results wait). A
// signed answer outside its contract - JSON of another shape, or a body that does not decode (hub.ErrUndecodable) -
// and a refusal that shows nothing about the result put that result behind the others (requeue).
func (a *Agent) postResults(ctx context.Context) bool {
	a.mu.Lock()
	ids := make([]string, 0, len(a.outbox))
	for id := range a.outbox {
		ids = append(ids, id)
	}
	sort.Slice(ids, func(i, j int) bool { return a.outbox[ids[i]].place < a.outbox[ids[j]].place })
	if len(ids) > MaxResultsPerRound {
		ids = ids[:MaxResultsPerRound]
	}
	waiting := make(map[string]Result, len(ids))
	for _, id := range ids {
		waiting[id] = a.outbox[id].result
	}
	a.mu.Unlock()
	for _, id := range ids {
		var answer json.RawMessage
		target := OrdersTarget + "/" + id + "/result"
		err := a.Hub.Call(ctx, "POST", target, waiting[id], &answer)
		var refusal *hub.Refusal
		switch {
		case err == nil:
			if state, ok := a.resultState(target, answer); ok {
				a.sent(id, map[string]any{"order_id": id, "state": state})
			} else {
				// an answer outside its contract does not show that the hub holds the result: it waits behind the others
				a.requeue(id, "answer_invalid")
			}
		case errors.As(err, &refusal) && finalRefusal(refusal):
			a.sent(id, map[string]any{"order_id": id, "state": nil, "refused": err.Error()})
		case errors.As(err, &refusal) && refusal.Refused():
			// a refusal of this request that shows nothing about the result: it waits behind the others
			a.requeue(id, err.Error())
		case errors.Is(err, hub.ErrUndecodable):
			// a signed answer that is no JSON is outside its contract like one of another shape: it waits behind the
			// others, so it never holds them back
			a.answerInvalid(target, "answer", nil)
			a.requeue(id, "answer_invalid")
		default:
			// the connection, a 429 or a 5xx: the hub took nothing, so the result waits and is sent after the pause
			a.Note("result_unsent", map[string]any{"order_id": id, "error": err.Error()})
			a.pace(err, target)
			return false
		}
	}
	return true
}

// finalRefusal is whether a signed refusal of a result shows that the hub will never hold it (ResultFinal).
func finalRefusal(refusal *hub.Refusal) bool {
	return refusal.Status == ResultFinalStatus && slices.Contains(ResultFinal, refusal.Code)
}

// sent ends the wait of the result of id once the hub holds it or never will, with its record (result_sent).
func (a *Agent) sent(id string, fields map[string]any) {
	a.queue.Lock()
	defer a.queue.Unlock()
	a.Note(sentEvent, fields)
	a.mu.Lock()
	delete(a.outbox, id)
	a.mu.Unlock()
}

// requeue puts the waiting result of id behind the other waiting results, with its record (result_requeued, the whole
// result and the reason), so a restart restores the same order and the result itself, also once the log no longer holds
// the record the result entered with. The result of id waits: only sent removes a result from the outbox after Restore,
// and only postResults of the one round that runs calls sent or requeue, once for each id it read from the outbox.
func (a *Agent) requeue(id, reason string) {
	a.queue.Lock()
	defer a.queue.Unlock()
	a.mu.Lock()
	waiting := a.outbox[id]
	a.mu.Unlock()
	fields := resultFields(id, waiting.result)
	fields["error"] = reason
	a.Note(requeuedEvent, fields)
	a.mu.Lock()
	a.queuedAt++
	waiting.place = a.queuedAt
	a.outbox[id] = waiting
	a.mu.Unlock()
}

func (a *Agent) fetch(ctx context.Context) {
	var answer struct {
		Orders  *[]json.RawMessage `json:"orders"`
		ReportS *int64             `json:"report_s"`
	}
	if err := a.Hub.Call(ctx, "GET", OrdersTarget, nil, &answer); err != nil {
		a.Note("orders_failed", map[string]any{"error": err.Error()})
		a.pace(err, OrdersTarget)
		return
	}
	switch {
	case answer.ReportS == nil:
		a.answerInvalid(OrdersTarget, "report_s", nil)
	default:
		if period, ok := reportPeriod(*answer.ReportS); ok {
			a.mu.Lock()
			a.period = period
			a.mu.Unlock()
		} else {
			a.answerInvalid(OrdersTarget, "report_s", *answer.ReportS)
		}
	}
	switch {
	case answer.Orders == nil:
		a.answerInvalid(OrdersTarget, "orders", nil)
	case len(*answer.Orders) > OpenOrdersMax:
		// more orders than the hub's queue holds: an answer outside its contract, of which none is taken
		a.answerInvalid(OrdersTarget, "orders", len(*answer.Orders))
	default:
		for _, raw := range *answer.Orders {
			a.take(ctx, raw)
		}
	}
}

// reportPeriod is the period the hub names in the answer of its orders route (`report_s`, contracts/api
// device-launcher-orders.response.json), which its contract fixes at the value of Period (E-71). An answer with
// another value is outside its contract and names none (false): the period stays Period, and the log names the answer
// (answer_invalid). RoundFloor keeps two rounds a second apart whatever the hub names.
func reportPeriod(seconds int64) (time.Duration, bool) {
	if seconds != int64(Period/time.Second) {
		return 0, false
	}
	return Period, true
}

// record keeps the result of an order that ended without running (an order that cannot be read), queues it for the
// hub and asks for a round at once (once per ended order).
func (a *Agent) record(id string, result Result) { a.end(id, "", result) }

// end notes `order_ended` with the whole result of an order (so a restart before the hub holds it sends the same while
// the log holds the record, Restore), removes the order's delete marker only once that record is in the log (a record
// that could not be written keeps the marker, so a restart answers the re-delivered delete `done`, not `not_found`),
// and then keeps the result,
// queues it for the hub and, for an order that ran on target, retires it from the running orders - these three under
// one hold of a.mu, so a re-delivery of the order (take) finds it running or finds its result, never neither, and is
// never carried out twice; the record and the change of the outbox under a.queue. A target whose call may still run
// (the result's settled channel, lima.Unsettled) stays busy and is held until that call's group is confirmed gone
// (unhold): no other order acts on the VM or image beside it (target_held). Then it asks for a round at once.
func (a *Agent) end(id, target string, result Result) {
	a.queue.Lock()
	if err := a.Note(endedEvent, resultFields(id, result)); err == nil && target != "" {
		a.unmarkDelete(id, target)
	}
	a.mu.Lock()
	a.keep(id, result)
	a.enqueue(id, result)
	held := target != "" && result.settled != nil
	if target != "" {
		delete(a.running, id)
		if held {
			a.held[target] = result.settled
		} else {
			delete(a.busy, target)
		}
	}
	a.mu.Unlock()
	a.queue.Unlock()
	if held {
		a.Note("target_held", map[string]any{"order_id": id, "target": target})
	}
	a.Kick()
}

// unhold frees target once the group of the call that held it is confirmed gone; whether it did. The caller holds a.mu.
func (a *Agent) unhold(target string) bool {
	settled, held := a.held[target]
	if !held {
		return false
	}
	select {
	case <-settled:
		delete(a.held, target)
		delete(a.busy, target)
		return true
	default:
		return false
	}
}

// take checks one order and begins it when it may run now. An order that runs, or whose result waits for the hub, is
// neither begun nor answered again - also one the memory of results (Remembered) no longer holds. While the
// outstanding results - waiting and running - are as many as the hub's queue holds orders (OpenOrdersMax), no order is
// taken: it stays queued at the hub, comes again with a later fetch and is noted (order_held).
func (a *Agent) take(ctx context.Context, raw json.RawMessage) {
	id := orders.ID(raw)
	if id == "" {
		a.Note("order_unreadable", nil)
		return
	}
	a.mu.Lock()
	_, runs := a.running[id]
	_, waits := a.outbox[id]
	previous, known := a.recorded[id]
	// only take adds to the outstanding results, one order at a time: the count can only fall until it does
	outstanding := len(a.running) + len(a.outbox)
	a.mu.Unlock()
	switch {
	case runs || waits:
		return
	case outstanding >= OpenOrdersMax:
		a.Note("order_held", map[string]any{"order_id": id, "outstanding": outstanding})
		return
	case known:
		// a repeated order returns the recorded result (section 4): the hub lacks it, so it waits for the next round
		// behind the results waiting already; no order ended, so it asks for no round at once (a hub that hands the
		// order out again and again never makes the loop spin)
		a.queueAgain(id, previous)
		return
	}
	order, fault := orders.Parse(raw, a.DeviceID, a.HubKey, a.Now())
	if fault != "" {
		a.record(id, failed(fault, nil))
		return
	}
	a.mu.Lock()
	freed := a.unhold(order.Target())
	// a blocked order stays queued at the hub and comes again with the next fetch; a held target stays so until the
	// call that held it is confirmed ended (end)
	blocked := len(a.running) >= MaxRunning || a.busy[order.Target()]
	if !blocked {
		a.running[id] = order.Target()
		a.busy[order.Target()] = true
	}
	a.mu.Unlock()
	if freed {
		a.Note("target_released", map[string]any{"target": order.Target()})
	}
	if blocked {
		return
	}
	a.Note("order_begun", map[string]any{"order_id": id, "kind": order.Kind, "target": order.Target()})
	go func() {
		result := a.Execute(context.WithoutCancel(ctx), order)
		if result.deferred {
			a.putBack(id, order.Target())
			return
		}
		a.end(id, order.Target(), result)
	}()
}

// queueAgain puts the recorded result of a repeated order behind the waiting results, with its record (result_queued).
func (a *Agent) queueAgain(id string, result Result) {
	a.queue.Lock()
	defer a.queue.Unlock()
	a.Note(queuedEvent, resultFields(id, result))
	a.mu.Lock()
	a.enqueue(id, result)
	a.mu.Unlock()
}

// putBack returns an order that did not begin (notBegun) without a result: its delete marker goes and it leaves the
// running orders, so the next fetch that hands it out takes it again; it asks for no round at once, so a budget used up
// for the minute never makes the loop spin.
func (a *Agent) putBack(id, target string) {
	a.Note("order_not_begun", map[string]any{"order_id": id, "fault": string(orders.Budget)})
	a.unmarkDelete(id, target)
	a.mu.Lock()
	delete(a.running, id)
	delete(a.busy, target)
	a.mu.Unlock()
}

// first runs the first limactl call of an order: a call the spawn budget refuses leaves the order not begun.
func (a *Agent) first(ctx context.Context, timeout time.Duration, args ...string) Result {
	text, err := a.Lima.Run(ctx, timeout, args...)
	if errors.Is(err, lima.ErrBudget) {
		return notBegun()
	}
	return limaResult(text, err)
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
		return a.deleteVM(ctx, order.ID, order.VMID)
	}
	return a.deleteImage(ctx, order.ID, order.ImageSHA256)
}

// step is the deadline of a step: its own, or what is left of the order's.
func step(ctx context.Context, limit time.Duration) time.Duration {
	if deadline, ok := ctx.Deadline(); ok && time.Until(deadline) < limit {
		return time.Until(deadline)
	}
	return limit
}

// limaResult is the result of a limactl call. A call whose group was not confirmed gone (lima.Unsettled) carries the
// channel of its settle, so its order's target stays unavailable until then (end); a group that lived on after a leader
// that ended well fails the order `limactl`, since a process of the call may still act on the VM.
func limaResult(text string, err error) Result {
	var result Result
	switch {
	case err == nil:
		return done()
	case errors.Is(err, lima.ErrBudget):
		return failed(orders.Budget, nil)
	case errors.Is(err, lima.ErrRecord):
		// the call was ended at once: without its record a restart could not end its group (L4)
		result = failed(orders.Disk, nil)
	case errors.Is(err, lima.ErrDeadline):
		result = failed(orders.Deadline, lima.TailOf(err, text))
	default:
		result = failed(orders.Limactl, lima.TailOf(err, text))
	}
	var unsettled *lima.Unsettled
	if errors.As(err, &unsettled) {
		result.settled = unsettled.Settled
	}
	return result
}

// imageFault is the fault of a failed image.Ensure ("" for none): `deadline` when the step's own deadline cut it short
// (images.ErrDeadline) or the order's deadline passed meanwhile (expired).
func imageFault(err error, expired bool) orders.Fault {
	switch {
	case err == nil:
		return ""
	case errors.Is(err, images.ErrDisk):
		return orders.Disk
	case errors.Is(err, images.ErrDigest):
		return orders.ImageDigest
	case expired, errors.Is(err, images.ErrDeadline):
		return orders.Deadline
	}
	return orders.ImageFetch
}

func (a *Agent) instanceDir(vm string) string { return filepath.Join(a.Config.LimaHome(), vm) }

// marker is the file in the run directory that names the start order of a VM from before its create until the
// instance directory holds the order's ID (state.OrderFile).
func (a *Agent) marker(vm string) string { return filepath.Join(a.Config.Run(), vm+orderMarker) }

// startOrder is the ID of the start order that made the instance of vm: its file in the instance directory, else the
// marker written before the create (a restart between the create and the move of the marker).
func (a *Agent) startOrder(dir, vm string) string {
	if id := state.ReadInstance(dir, vm).Order; id != "" {
		return id
	}
	raw, err := whole.Read(a.marker(vm), maxMarker)
	if err != nil {
		return ""
	}
	return strings.TrimSpace(string(raw))
}

// adopt moves the marker of vm into its instance directory.
func (a *Agent) adopt(dir, vm, id string) error {
	if err := writeWhole(filepath.Join(dir, state.OrderFile), []byte(id+"\n")); err != nil {
		return err
	}
	_ = os.Remove(a.marker(vm))
	return nil
}

func (a *Agent) start(ctx context.Context, order *orders.Order) Result {
	spec := order.Start
	dir := a.instanceDir(spec.VMID)
	if _, err := os.Lstat(dir); err == nil {
		if a.startOrder(dir, spec.VMID) != order.ID {
			return failed(orders.Exists, nil)
		}
		// the same start order after a restart: what is missing of it
		if err := a.adopt(dir, spec.VMID, order.ID); err != nil {
			return failed(orders.Disk, nil)
		}
		switch state.ReadInstance(dir, spec.VMID).State {
		case state.Running:
			return done()
		case state.Broken:
			// a create cut short left the directory without its lima.yaml or disk, or the host agent's state cannot be
			// established: nothing is started on it, and the order fails visibly; the hub decides what follows
			text := "the instance " + spec.VMID + " of this order is Broken: it is not started"
			return failed(orders.Disk, &text)
		}
		// the first call of this process for the order: refused by the budget, the order waits for a later round
		return a.first(ctx, step(ctx, StartDeadline), "--tty=false", "start", spec.VMID)
	}
	image := spec.Image
	// the room that stays free after a fetch is the order's (reserve_gib), never the launcher's; no order of this
	// revision's contract names an image's address (#2231, ML-05 part 2, adds it), so an image the launcher does not
	// hold fails `image_fetch`
	path, release, err := a.Images.Ensure(ctx, image.SHA256, image.Size, spec.ReserveBytes(), noAddress,
		step(ctx, FetchDeadline))
	if fault := imageFault(err, errors.Is(ctx.Err(), context.DeadlineExceeded)); fault != "" {
		return failed(fault, nil)
	}
	// the image stays in use until limactl create read it: a delete of it waits until then
	result, created := a.create(ctx, order, path)
	release()
	if !created {
		return result
	}
	// the second call of the order, which began with its create: a refusal of the budget here fails it `budget`
	return limaResult(a.Lima.Run(ctx, step(ctx, StartDeadline), "--tty=false", "start", spec.VMID))
}

// create makes the instance of a start order from the image at path and moves the order's marker into it; false with
// the result of the failure when it did not.
func (a *Agent) create(ctx context.Context, order *orders.Order, path string) (Result, bool) {
	spec := order.Start
	dir := a.instanceDir(spec.VMID)
	yaml, err := lima.Template(lima.Spec{
		VMID: spec.VMID, ImagePath: path, ImageSHA256: spec.Image.SHA256, CPUs: spec.CPUs,
		MemoryMiB: spec.MemoryMiB, DiskGiB: spec.DiskGiB, Network: a.Config.Network, BootB64u: spec.BootB64u,
	})
	if err != nil {
		return failed(orders.Schema, nil), false
	}
	// the order's ID before the create: a restart while limactl creates finds it and finishes the same order
	if err := writeWhole(a.marker(spec.VMID), []byte(order.ID+"\n")); err != nil {
		return failed(orders.Disk, nil), false
	}
	// the template holds the VM's boot data: it goes on every return of the create, also after a write that created it
	// and then failed (D-2020-9 and its amendment of 2026-12-23)
	template := filepath.Join(a.Config.Run(), spec.VMID+".yaml")
	defer os.Remove(template)
	if err := writeWhole(template, yaml); err != nil {
		_ = os.Remove(a.marker(spec.VMID))
		return failed(orders.Disk, nil), false
	}
	text, err := a.Lima.Run(ctx, step(ctx, CreateDeadline), "--tty=false", "create", "--name="+spec.VMID, template)
	_ = os.Remove(template)
	if err != nil {
		if _, missing := os.Lstat(dir); missing != nil {
			_ = os.Remove(a.marker(spec.VMID))
		}
		if errors.Is(err, lima.ErrBudget) {
			// the create is the order's first call: nothing was started, and the order waits for a later round
			return notBegun(), false
		}
		return limaResult(text, err), false
	}
	if err := a.adopt(dir, spec.VMID, order.ID); err != nil {
		return failed(orders.Disk, nil), false
	}
	return done(), true
}

func (a *Agent) stop(ctx context.Context, vm string) Result {
	dir := a.instanceDir(vm)
	if _, err := os.Lstat(dir); err != nil {
		return failed(orders.NotFound, nil)
	}
	if state.ReadInstance(dir, vm).State == state.Stopped {
		return done()
	}
	return a.first(ctx, step(ctx, StopDeadline), "--tty=false", "stop", vm)
}

// deleteMarker is the file in the run directory that names the delete order of target (a VM, or `image:<sha>`) from
// before the removal until the order's result is in the log (end).
func (a *Agent) deleteMarker(target string) string {
	return filepath.Join(a.Config.Run(), strings.Replace(target, "image:", "image-", 1)+deleteSuffix)
}

// markDelete names the delete order id in the marker of target before the removal.
func (a *Agent) markDelete(id, target string) error {
	return writeWhole(a.deleteMarker(target), []byte(id+"\n"))
}

// marked is whether the marker of target names the order id.
func (a *Agent) marked(id, target string) bool {
	raw, err := whole.Read(a.deleteMarker(target), maxMarker)
	return err == nil && strings.TrimSpace(string(raw)) == id
}

// unmarkDelete removes the marker of target once the result of the order id is recorded; a marker of another order
// stays.
func (a *Agent) unmarkDelete(id, target string) {
	if a.marked(id, target) {
		_ = os.Remove(a.deleteMarker(target))
	}
}

// gone is the result of a delete whose target is not there: `done` when the marker shows this order removed it before a
// restart (the result was not yet recorded), else `not_found`.
func (a *Agent) gone(id, target string) Result {
	if a.marked(id, target) {
		return done()
	}
	return failed(orders.NotFound, nil)
}

func (a *Agent) deleteVM(ctx context.Context, id, vm string) Result {
	if _, err := os.Lstat(a.instanceDir(vm)); err != nil {
		return a.gone(id, vm)
	}
	if err := a.markDelete(id, vm); err != nil {
		return failed(orders.Disk, nil)
	}
	result := a.first(ctx, step(ctx, DeleteDeadline), "--tty=false", "delete", "--force", vm)
	if _, err := os.Lstat(a.instanceDir(vm)); err != nil {
		_ = os.Remove(a.marker(vm))
	}
	return result
}

// deleteImage removes an image no start uses; one a start holds until its create read it is waited for within
// DeleteDeadline and the order's deadline, then the order fails `deadline` and the file stays.
func (a *Agent) deleteImage(ctx context.Context, id, sha string) Result {
	target := "image:" + sha
	if _, err := os.Lstat(a.Images.Path(sha)); err != nil {
		return a.gone(id, target)
	}
	if err := a.markDelete(id, target); err != nil {
		return failed(orders.Disk, nil)
	}
	ctx, cancel := context.WithTimeout(ctx, step(ctx, DeleteDeadline))
	defer cancel()
	err := a.Images.Delete(ctx, sha)
	switch {
	case err == nil:
		return done()
	case errors.Is(err, images.ErrNotFound):
		return failed(orders.NotFound, nil)
	case errors.Is(err, images.ErrInUse):
		return failed(orders.Deadline, nil)
	}
	return failed(orders.Disk, nil)
}

// Running is the IDs of the orders carried out now (tests).
func (a *Agent) Running() int {
	a.mu.Lock()
	defer a.mu.Unlock()
	return len(a.running)
}

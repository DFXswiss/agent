package agent

// The launcher's closed list of functions (ADR-2020 section 3) against a hub double and a limactl double that keeps
// Lima's instance directories: start, stop and delete of a VM, delete of an image, the faults of the contract, the
// recorded result of a repeated order and the report.

import (
	"bytes"
	"context"
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"

	"github.com/DFXswiss/agent/launcher/internal/config"
	"github.com/DFXswiss/agent/launcher/internal/images"
	"github.com/DFXswiss/agent/launcher/internal/lima"
	"github.com/DFXswiss/agent/launcher/internal/orders"
	"github.com/DFXswiss/agent/launcher/internal/report"
	"github.com/DFXswiss/agent/launcher/internal/spawn"
	"github.com/DFXswiss/agent/launcher/internal/state"
)

const (
	device       = "0193002d-0000-7000-8000-000000000001"
	imageAddress = "https://executor.example/archive/v1/images/the-image"
)

// limactlDouble keeps instance directories like the pinned Lima (its VZ layout: one file `disk`, no `diffdisk` and
// `basedisk`): create copies the template, start starts a living stand-in of the host agent, stop ends it, delete
// removes the directory. Every call is appended to calls. Like Lima's host agent, which limactl starts in a process
// group of its own (Setpgid before its exec) and waits for, the stand-in leaves the call's group before start returns:
// it writes its pid only after setpgrp, and start returns once the pid is there, so the runner's end of what a call
// leaves in its own group never reaches it. The create of vm-00002011 leaves a member in the call's group that no kill
// can end: a child of a process outside the group joins it and ends unreaped (a zombie keeps its group), and the create
// ends with 0 without a directory.
const limactlDouble = `#!/bin/sh
echo "$*" >> "$LIMA_HOME/../calls"
cmd="$2"
case "$cmd" in
create) name="${3#--name=}"; [ "$name" = vm-0000fa11 ] && { echo "FATA[0000] the disk is full" >&2; exit 3; }
  [ "$name" = vm-00002011 ] && { m="$LIMA_HOME/../member"; g=$$
    perl -e 'my ($m, $g) = @ARGV; setpgrp(0, 0) or die; defined(my $c = fork()) or die;
      if ($c == 0) { setpgrp(0, $g) or die; open(my $j, ">", "$m.joined") or die; close $j; exit 0 }
      open(my $f, ">", "$m.new") or die; print $f "$$\n"; close $f; rename("$m.new", $m) or die; sleep 60' \
      "$m" "$g" >/dev/null 2>&1 &
    n=0; while { [ ! -s "$m" ] || [ ! -e "$m.joined" ]; } && [ "$n" -lt 200 ]; do sleep 0.05; n=$((n + 1)); done
    exit 0; }
  mkdir -p "$LIMA_HOME/$name"; cp "$4" "$LIMA_HOME/$name/lima.yaml"; echo disk > "$LIMA_HOME/$name/disk"
  if [ "$name" = vm-0000dead ]; then mkdir -p "$LIMA_HOME/$name/agent-order"; fi ;;
start) pid="$LIMA_HOME/$3/ha.pid"; rm -f "$pid"
  perl -e 'setpgrp(0, 0) or die; my $p = shift; open(my $f, ">", "$p.new") or die; print $f "$$\n"; close $f;
    rename("$p.new", $p) or die; exec @ARGV' "$pid" sleep 60 >/dev/null 2>&1 &
  n=0; while [ ! -s "$pid" ] && [ "$n" -lt 200 ]; do sleep 0.05; n=$((n + 1)); done
  [ -s "$pid" ] || { echo "the host agent did not start" >&2; exit 1; } ;;
stop) kill "$(cat "$LIMA_HOME/$3/ha.pid")"; rm -f "$LIMA_HOME/$3/ha.pid" ;;
delete) case "$4" in vm-000051*) sleep 1 ;; esac
  [ -f "$LIMA_HOME/$4/ha.pid" ] && kill "$(cat "$LIMA_HOME/$4/ha.pid")"; rm -rf "$LIMA_HOME/$4" ;;
esac
`

// fakeHub is the hub double. By default it hands out every order of its queue in every round, also one it holds a
// result of, so the tests reach the launcher's answer to a repeated order; with firstEnds it hands out, like the real
// hub (agent_hub.launcher.orders: the first result ends a queued order), only the orders without a result. It records
// every result posted, so a second post of one order shows.
type fakeHub struct {
	mu        sync.Mutex
	orders    []json.RawMessage
	results   map[string][]Result
	reports   []report.Report
	down      bool
	firstEnds bool
	// reportS is the report_s of the orders answer (nil: the hub's 15); omitReportS leaves it out
	reportS     any
	omitReportS bool
}

// open is the orders the double hands out now. The caller holds h.mu.
func (h *fakeHub) open() []json.RawMessage {
	if !h.firstEnds {
		return h.orders
	}
	queued := []json.RawMessage{}
	for _, raw := range h.orders {
		if len(h.results[orders.ID(raw)]) == 0 {
			queued = append(queued, raw)
		}
	}
	return queued
}

func (h *fakeHub) Call(_ context.Context, method, target string, body any, into any) error {
	h.mu.Lock()
	defer h.mu.Unlock()
	if h.down {
		return errors.New("hub: dial tcp: i/o timeout")
	}
	raw, _ := json.Marshal(body)
	var answer any
	switch {
	case method == "POST" && target == ReportTarget:
		var got report.Report
		_ = json.Unmarshal(raw, &got)
		h.reports = append(h.reports, got)
		answer = map[string]int{"open_orders": len(h.open())}
	case method == "GET" && target == OrdersTarget:
		listed := map[string]any{"orders": h.open(), "report_s": 15}
		if h.reportS != nil {
			listed["report_s"] = h.reportS
		}
		if h.omitReportS {
			delete(listed, "report_s")
		}
		answer = listed
	case method == "POST" && strings.HasSuffix(target, "/result"):
		id := strings.TrimSuffix(strings.TrimPrefix(target, OrdersTarget+"/"), "/result")
		var result Result
		_ = json.Unmarshal(raw, &result)
		h.results[id] = append(h.results[id], result)
		answer = map[string]string{"state": result.Outcome}
	default:
		return fmt.Errorf("no route %s %s", method, target)
	}
	encoded, _ := json.Marshal(answer)
	return json.Unmarshal(encoded, into)
}

type world struct {
	agent  *Agent
	hub    *fakeHub
	key    ed25519.PrivateKey
	home   string
	image  []byte
	serial int
}

func newWorld(t *testing.T) *world {
	t.Helper()
	home := t.TempDir()
	limactl := filepath.Join(home, "limactl")
	if err := os.WriteFile(limactl, []byte(limactlDouble), 0o755); err != nil {
		t.Fatal(err)
	}
	cfg := config.Config{Schema: config.Schema, HubURL: "https://hub.example", Home: home, Limactl: limactl,
		MaxVMs: 4, Network: "user"}
	for _, dir := range []string{cfg.LimaHome(), cfg.Images(), cfg.Run()} {
		os.MkdirAll(dir, 0o700)
	}
	public, private, _ := ed25519.GenerateKey(nil)
	w := &world{hub: &fakeHub{results: map[string][]Result{}}, key: private, home: home,
		image: bytes.Repeat([]byte("image"), 1000)}
	store := &images.Store{
		Dir:  cfg.Images(),
		Free: func(string) (uint64, error) { return 1 << 40, nil },
		Fetch: func(_ context.Context, address string, out io.Writer, limit int64, _ time.Duration) (int64, error) {
			if address != imageAddress {
				return 0, errors.New("no such address")
			}
			n, err := out.Write(w.image)
			return int64(n), err
		},
	}
	w.agent = &Agent{
		Config: cfg, DeviceID: device, HubKey: public, Hub: w.hub, Images: store, Version: "2026.1223.1200",
		Lima: &lima.Runner{Limactl: limactl, Env: lima.Environment(cfg.LimaHome(), home), Dir: home,
			Budget: spawn.NewBounded(nil, spawn.MaxConcurrent, spawn.PerMinute)},
		Measure: func() (report.Capacity, report.Health) {
			return report.Capacity{CPUCores: 8, MemoryMiB: 16384}, report.Health{}
		},
	}
	w.agent.Init()
	t.Cleanup(func() {
		instances, _ := state.Instances(cfg.LimaHome())
		for _, instance := range instances {
			w.agent.Lima.Run(context.Background(), 5*time.Second, "--tty=false", "delete", "--force", instance.VMID)
		}
	})
	return w
}

func (w *world) digest() string {
	sum := sha256.Sum256(w.image)
	return hex.EncodeToString(sum[:])
}

// order is one signed order of the hub double; it returns its ID.
func (w *world) order(t *testing.T, kind string, params map[string]any) string {
	t.Helper()
	w.serial++
	id := fmt.Sprintf("0193002d-0000-7000-8000-%012d", w.serial)
	now := time.Now().UTC()
	raw, _ := json.Marshal(map[string]any{
		"schema": orders.SchemaOrder, "id": id, "device_id": device, "kind": kind,
		"created_at": now.Format(orders.TimeLayout), "expires_at": now.Add(5 * time.Minute).Format(orders.TimeLayout),
		"params": params,
	})
	signed, err := orders.Sign(raw, w.key, "hub-test-1")
	if err != nil {
		t.Fatal(err)
	}
	w.hub.mu.Lock()
	w.hub.orders = append(w.hub.orders, signed)
	w.hub.mu.Unlock()
	return id
}

// holdImage puts the world's image into the launcher's store, so a start without an address finds it held
// (TestAStartFetchesAnImageItDoesNotHoldFromTheOrdersAddress fetches one).
func (w *world) holdImage(t *testing.T) {
	t.Helper()
	path := w.agent.Images.Path(w.digest())
	if _, err := os.Lstat(path); err == nil {
		return
	}
	if err := os.WriteFile(path, w.image, 0o600); err != nil {
		t.Fatal(err)
	}
}

func (w *world) start(t *testing.T, vm string) string {
	w.holdImage(t)
	return w.order(t, "start", map[string]any{
		"vm_id": vm, "image": map[string]any{"sha256": w.digest(), "size_bytes": len(w.image)},
		"cpus":       2,
		"memory_mib": 4096, "disk_gib": 40, "network": "platform", "boot": "I2Nsb3VkLWNvbmZpZwo", "reserve_gib": 8,
	})
}

// settle runs rounds until every order of the hub double has a result, then clears the hub double's queue.
func (w *world) settle(t *testing.T) {
	t.Helper()
	deadline := time.Now().Add(20 * time.Second)
	for time.Now().Before(deadline) {
		w.agent.Round(context.Background())
		w.hub.mu.Lock()
		open := 0
		for _, raw := range w.hub.orders {
			if len(w.hub.results[orders.ID(raw)]) == 0 {
				open++
			}
		}
		if open == 0 && w.agent.Running() == 0 {
			w.hub.orders = nil
			w.hub.mu.Unlock()
			return
		}
		w.hub.mu.Unlock()
		time.Sleep(50 * time.Millisecond)
	}
	t.Fatal("the orders did not end")
}

func (w *world) result(t *testing.T, id string) Result {
	t.Helper()
	w.hub.mu.Lock()
	defer w.hub.mu.Unlock()
	found := w.hub.results[id]
	if len(found) == 0 {
		t.Fatalf("no result of %s", id)
	}
	return found[len(found)-1]
}

func faultOf(r Result) string {
	if r.Fault == nil {
		return ""
	}
	return string(*r.Fault)
}

func (w *world) answered(id string) bool {
	w.hub.mu.Lock()
	defer w.hub.mu.Unlock()
	return len(w.hub.results[id]) > 0
}

// A create whose leader ended with 0 while a member of its group lives on past the settle (the double's vm-00002011):
// the order fails `limactl`, and its VM stays held - a second start of the same VM is neither carried out nor answered,
// while a stop of another VM is.
func TestAVMWhoseCallWasNotConfirmedEndedStaysHeld(t *testing.T) {
	w := newWorld(t)
	member := filepath.Join(w.home, "member")
	t.Cleanup(func() {
		// the parent of the unreaped member; once it ends, the member is reaped by the runner's init
		raw, _ := os.ReadFile(member)
		if pid, err := strconv.Atoi(strings.TrimSpace(string(raw))); err == nil && pid > 1 {
			_ = syscall.Kill(pid, syscall.SIGKILL)
		}
	})
	first := w.start(t, "vm-00002011")
	w.settle(t)
	got := w.result(t, first)
	if got.Outcome != "failed" || faultOf(got) != string(orders.Limactl) || got.Tail == nil ||
		!strings.Contains(*got.Tail, lima.ErrLingered.Error()) {
		t.Fatalf("the create whose group lived on gave %+v", got)
	}
	second := w.start(t, "vm-00002011")
	other := w.order(t, "stop", map[string]any{"vm_id": "vm-000000ff"})
	for i := 0; i < 200 && !w.answered(other); i++ {
		w.agent.Round(context.Background())
		time.Sleep(50 * time.Millisecond)
	}
	for i := 0; i < 3; i++ {
		w.agent.Round(context.Background())
	}
	if got := w.result(t, other); faultOf(got) != string(orders.NotFound) {
		t.Fatalf("the order for another VM gave %+v", got)
	}
	if w.answered(second) || w.agent.Running() != 0 {
		t.Fatal("a second order for the held VM was carried out")
	}
	if n := strings.Count(calls(t, w), " create "); n != 1 {
		t.Fatalf("%d creates of the held VM:\n%s", n, calls(t, w))
	}
	w.agent.mu.Lock()
	_, held := w.agent.held["vm-00002011"]
	busy := w.agent.busy["vm-00002011"]
	w.agent.mu.Unlock()
	if !held || !busy {
		t.Fatal("the VM of a call not confirmed ended was given free")
	}
}

// A stop is answered `done` without a call only for a confirmed end (a pid file of a process that ended); a pid file that
// names no process ID or cannot be read (a link) leaves the end unestablished: limactl stop is called, and what it
// answers is the order's result, never a `done` without a call.
func TestOnlyAConfirmedEndAnswersAStopWithoutACall(t *testing.T) {
	w := newWorld(t)
	ended := filepath.Join(w.home, "ended")
	if err := os.WriteFile(ended, []byte("no process\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	for vm, pid := range map[string]string{"vm-0000a001": "stale", "vm-0000a002": "not a number\n", "vm-0000a003": "link"} {
		dir := filepath.Join(w.agent.Config.LimaHome(), vm)
		os.MkdirAll(dir, 0o700)
		os.WriteFile(filepath.Join(dir, "lima.yaml"), []byte("disk: \"40GiB\"\n"), 0o600)
		os.WriteFile(filepath.Join(dir, "disk"), []byte("disk"), 0o600)
		switch pid {
		case "stale":
			gone := exec.Command("/bin/true")
			if err := gone.Run(); err != nil {
				t.Fatal(err)
			}
			os.WriteFile(filepath.Join(dir, "ha.pid"), []byte(strconv.Itoa(gone.Process.Pid)+"\n"), 0o600)
		case "link":
			os.Symlink(ended, filepath.Join(dir, "ha.pid"))
		default:
			os.WriteFile(filepath.Join(dir, "ha.pid"), []byte(pid), 0o600)
		}
	}
	stale := w.order(t, "stop", map[string]any{"vm_id": "vm-0000a001"})
	malformed := w.order(t, "stop", map[string]any{"vm_id": "vm-0000a002"})
	linked := w.order(t, "stop", map[string]any{"vm_id": "vm-0000a003"})
	w.settle(t)
	if got := w.result(t, stale); got.Outcome != "done" || strings.Contains(calls(t, w), "stop vm-0000a001") {
		t.Fatalf("the stop of a VM whose host agent ended gave %+v\n%s", got, calls(t, w))
	}
	for vm, id := range map[string]string{"vm-0000a002": malformed, "vm-0000a003": linked} {
		// the double's stop ends with its last command, rm: the order is `done` by limactl's answer, after the call
		if got := w.result(t, id); got.Outcome != "done" || !strings.Contains(calls(t, w), "stop "+vm) {
			t.Fatalf("the stop of %s, whose end is not established, gave %+v\n%s", vm, got, calls(t, w))
		}
	}
}

func TestStartStopAndDeleteAVMAndTheReportShowsIt(t *testing.T) {
	w := newWorld(t)
	id := w.start(t, "vm-0000abcd")
	w.settle(t)
	if got := w.result(t, id); got.Outcome != "done" || got.Schema != ResultSchema || got.Fault != nil {
		t.Fatalf("start: %+v", got)
	}
	got := w.agent.Report()
	if len(got.Instances) != 1 || got.Instances[0] != (report.Instance{VMID: "vm-0000abcd", State: state.Running}) {
		t.Fatalf("report instances %+v", got.Instances)
	}
	if len(got.Images) != 1 || got.Images[0].SHA256 != w.digest() || got.Capacity.DiskGrowthMiB == 0 {
		t.Fatalf("report images %+v capacity %+v", got.Images, got.Capacity)
	}
	if entries, _ := os.ReadDir(w.agent.Config.Run()); len(entries) != 0 {
		t.Fatal("the template with the boot data stayed in the launcher's files")
	}
	yaml, _ := os.ReadFile(filepath.Join(w.agent.Config.LimaHome(), "vm-0000abcd", "lima.yaml"))
	if !strings.Contains(string(yaml), `content: "I2Nsb3VkLWNvbmZpZwo"`) || !strings.Contains(string(yaml), "cpus: 2") {
		t.Fatalf("the instance was not created from the order:\n%s", yaml)
	}
	stop := w.order(t, "stop", map[string]any{"vm_id": "vm-0000abcd"})
	w.settle(t)
	if got := w.result(t, stop); got.Outcome != "done" {
		t.Fatalf("stop %+v", got)
	}
	if instances, _ := state.Instances(w.agent.Config.LimaHome()); instances[0].State != state.Stopped {
		t.Fatalf("after the stop %+v", instances)
	}
	del := w.order(t, "delete", map[string]any{"vm_id": "vm-0000abcd"})
	w.settle(t)
	if got := w.result(t, del); got.Outcome != "done" {
		t.Fatalf("delete %+v", got)
	}
	image := w.order(t, "delete", map[string]any{"image_sha256": w.digest()})
	w.settle(t)
	if got := w.result(t, image); got.Outcome != "done" {
		t.Fatalf("delete image %+v", got)
	}
	got = w.agent.Report()
	if len(got.Instances) != 0 || len(got.Images) != 0 || len(got.Running) != 0 {
		t.Fatalf("after the deletes %+v", got)
	}
	// the markers of the deletes went with their recorded results
	if entries, _ := os.ReadDir(w.agent.Config.Run()); len(entries) != 0 {
		t.Fatalf("markers stayed after the results were recorded: %v", entries)
	}
}

func TestARepeatedOrderReturnsTheRecordedResultAndRunsNothing(t *testing.T) {
	w := newWorld(t)
	id := w.start(t, "vm-0000abcd")
	w.settle(t)
	calls, _ := os.ReadFile(filepath.Join(w.home, "calls"))
	w.hub.mu.Lock()
	w.hub.orders = append(w.hub.orders, w.agent.recordedRaw(t, id, w))
	w.hub.mu.Unlock()
	w.agent.Round(context.Background())
	w.agent.Round(context.Background())
	again, _ := os.ReadFile(filepath.Join(w.home, "calls"))
	if string(again) != string(calls) {
		t.Fatalf("a repeated order called limactl again:\n%s", again)
	}
	if results := w.hub.results[id]; len(results) < 2 || results[len(results)-1].Outcome != "done" {
		t.Fatalf("results %+v", results)
	}
}

// recordedRaw re-signs the start order of id unchanged, as the hub would hand it out again.
func (a *Agent) recordedRaw(t *testing.T, id string, w *world) json.RawMessage {
	t.Helper()
	now := time.Now().UTC()
	raw, _ := json.Marshal(map[string]any{
		"schema": orders.SchemaOrder, "id": id, "device_id": device, "kind": "stop",
		"created_at": now.Format(orders.TimeLayout), "expires_at": now.Add(time.Minute).Format(orders.TimeLayout),
		"params": map[string]any{"vm_id": "vm-0000abcd"},
	})
	signed, _ := orders.Sign(raw, w.key, "hub-test-1")
	return signed
}

func TestTheFaultsOfTheContract(t *testing.T) {
	w := newWorld(t)
	missing := w.order(t, "stop", map[string]any{"vm_id": "vm-000000ff"})
	unknown := w.order(t, "reboot", map[string]any{"vm_id": "vm-000000ff"})
	noImage := w.order(t, "delete", map[string]any{"image_sha256": strings.Repeat("0", 64)})
	w.settle(t)
	for id, want := range map[string]string{missing: "not_found", unknown: "order_unknown", noImage: "not_found"} {
		if got := w.result(t, id); got.Outcome != "failed" || faultOf(got) != want {
			t.Fatalf("%s: %+v, want %s", id, got, want)
		}
	}
	first := w.start(t, "vm-0000abcd")
	w.settle(t)
	second := w.start(t, "vm-0000abcd")
	w.settle(t)
	if faultOf(w.result(t, first)) != "" || faultOf(w.result(t, second)) != "exists" {
		t.Fatal("a second start of a VM must fail exists")
	}
	// a held file whose bytes are not the image's is replaced only by a checked fetch, and these orders name no address
	// to fetch the image from, so the file stays and the start fails image_fetch, as one of an image the launcher does
	// not hold
	wrong := strings.Repeat("1", 64)
	write(t, w.agent.Images.Path(wrong), "other bytes")
	wrongHeld := w.order(t, "start", map[string]any{
		"vm_id": "vm-0000abce", "cpus": 1, "memory_mib": 1024, "disk_gib": 10, "network": "platform", "boot": "eA", "reserve_gib": 8,
		"image": map[string]any{"sha256": wrong, "size_bytes": 11},
	})
	notHeld := w.order(t, "start", map[string]any{
		"vm_id": "vm-0000abcf", "cpus": 1, "memory_mib": 1024, "disk_gib": 10, "network": "platform", "boot": "eA", "reserve_gib": 8,
		"image": map[string]any{"sha256": strings.Repeat("2", 64), "size_bytes": 11},
	})
	w.settle(t)
	for name, id := range map[string]string{"a wrong held image": wrongHeld, "an image not held": notHeld} {
		if got := w.result(t, id); faultOf(got) != "image_fetch" || got.Tail != nil {
			t.Fatalf("%s gave %+v", name, got)
		}
	}
	if raw, err := os.ReadFile(w.agent.Images.Path(wrong)); err != nil || string(raw) != "other bytes" {
		t.Fatal("a held file that is not the image was removed without a checked fetch to replace it")
	}
	unsigned, _ := json.Marshal(map[string]any{"schema": orders.SchemaOrder, "id": "0193002d-0000-7000-8000-000000000999"})
	w.hub.orders = append(w.hub.orders, unsigned)
	w.settle(t)
	if faultOf(w.result(t, "0193002d-0000-7000-8000-000000000999")) != "signature" {
		t.Fatal("an unsigned order must fail signature")
	}
}

// A start of an image the launcher does not hold fetches it from the address the hub signed into the order (ML-05),
// checks it and creates the VM from it; the image stays held afterwards.
func TestAStartFetchesAnImageItDoesNotHoldFromTheOrdersAddress(t *testing.T) {
	w := newWorld(t)
	id := w.order(t, "start", map[string]any{
		"vm_id": "vm-0000abcd", "cpus": 1, "memory_mib": 1024, "disk_gib": 10, "network": "platform", "boot": "eA", "reserve_gib": 8,
		"image": map[string]any{"sha256": w.digest(), "size_bytes": len(w.image), "address": imageAddress},
	})
	w.settle(t)
	if got := w.result(t, id); got.Outcome != "done" || faultOf(got) != "" {
		t.Fatalf("a start of an image fetched from its address gave %+v", got)
	}
	if raw, err := os.ReadFile(w.agent.Images.Path(w.digest())); err != nil || !bytes.Equal(raw, w.image) {
		t.Fatal("the fetched image is not held")
	}
}

func TestAnUnreachableHubLeavesTheVMsAsTheyAreAndTheLoopGoesOn(t *testing.T) {
	w := newWorld(t)
	w.start(t, "vm-0000abcd")
	w.settle(t)
	w.hub.mu.Lock()
	w.hub.down = true
	w.hub.mu.Unlock()
	ctx, cancel := context.WithTimeout(context.Background(), 2500*time.Millisecond)
	defer cancel()
	if err := w.agent.Run(ctx); err != nil {
		t.Fatalf("the loop ended: %v", err)
	}
	instances, _ := state.Instances(w.agent.Config.LimaHome())
	if len(instances) != 1 || instances[0].State != state.Running {
		t.Fatalf("the VM changed while the hub was unreachable: %+v", instances)
	}
	records, _ := os.ReadFile(filepath.Join(w.home, "calls"))
	if strings.Contains(string(records), "stop") || strings.Contains(string(records), "delete") {
		t.Fatal("the launcher stopped or deleted a VM by its own rule")
	}
}

func TestTheLoopReportsAtOnceAndAfterEveryOrder(t *testing.T) {
	w := newWorld(t)
	ctx, cancel := context.WithCancel(context.Background())
	ended := make(chan error, 1)
	go func() { ended <- w.agent.Run(ctx) }()
	time.Sleep(300 * time.Millisecond)
	id := w.order(t, "stop", map[string]any{"vm_id": "vm-000000ff"})
	w.agent.Kick()
	deadline := time.Now().Add(10 * time.Second)
	for time.Now().Before(deadline) {
		w.hub.mu.Lock()
		reports, results := len(w.hub.reports), len(w.hub.results[id])
		w.hub.mu.Unlock()
		if reports >= 3 && results == 1 {
			cancel()
			<-ended
			return
		}
		time.Sleep(50 * time.Millisecond)
	}
	cancel()
	t.Fatalf("reports %d", len(w.hub.reports))
}

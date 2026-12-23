package report

import (
	"encoding/json"
	"testing"
	"time"

	"github.com/DFXswiss/agent/launcher/internal/state"
	"github.com/DFXswiss/agent/launcher/internal/watchdog"
)

func TestTheReportCarriesTheVMsTheirGrowthAndNeverANullList(t *testing.T) {
	started := time.Date(2026, 12, 23, 12, 0, 0, 0, time.UTC)
	now := started.Add(90 * time.Second)
	instances := []state.Instance{
		{VMID: "vm-0000000a", State: state.Running, AllocatedMiB: 1000, DiskMiB: 40960},
		{VMID: "vm-0000000b", State: state.Broken, AllocatedMiB: 5000, DiskMiB: 0},
	}
	images := []state.Image{{SHA256: "ab", Size: 7}}
	got := Build("2026.1223.1200", started, now, instances, images, Capacity{CPUCores: 8}, Health{Threads: 3},
		[]string{"0193002d-0000-7000-8000-000000000001"}, &watchdog.Evidence{Trigger: "deadline"})
	if got.Schema != Schema || got.UptimeS != 90 || got.MeasuredAt != "2026-12-23T12:01:30.000Z" {
		t.Fatalf("%+v", got)
	}
	// only a disk below its size grows: 40960 - 1000
	if got.Capacity.DiskGrowthMiB != 39960 || len(got.Capacity.VMDisks) != 2 || got.Capacity.CPUCores != 8 {
		t.Fatalf("%+v", got.Capacity)
	}
	if len(got.Instances) != 2 || got.Images[0].Size != 7 || got.Running[0] == "" || got.Evidence.Trigger != "deadline" ||
		got.Health.Threads != 3 {
		t.Fatalf("%+v", got)
	}
	empty := Build("1.0.0", now, started, nil, nil, Capacity{}, Health{}, nil, nil)
	raw, _ := json.Marshal(empty)
	var fields map[string]any
	_ = json.Unmarshal(raw, &fields)
	for _, list := range []string{"instances", "images", "running"} {
		if _, ok := fields[list].([]any); !ok {
			t.Fatalf("%s is no list: %s", list, raw)
		}
	}
	if empty.UptimeS != 0 || fields["evidence"] != nil {
		t.Fatalf("a clock that went back gave %d", empty.UptimeS)
	}
	if MiB(3<<20+5) != 3 {
		t.Fatal("MiB rounds down")
	}
}

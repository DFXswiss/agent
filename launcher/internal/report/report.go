// Package report builds the launcher's report (ADR-2020 section 3 point 4, contracts/launcher/objects.json report
// launcher-report/v1): the state of every VM as Lima writes it, the images, the capacity, the launcher's health with
// the counters of its limits, the orders it is carrying out and the evidence snapshot of D-2020-17 when one was taken
// since the last report. It carries no content of a VM, no log of a VM and no credential.
package report

import (
	"time"

	"github.com/DFXswiss/agent/launcher/internal/state"
	"github.com/DFXswiss/agent/launcher/internal/watchdog"
)

// Schema is the version of the report.
const Schema = "launcher-report/v1"

// Instance is one VM.
type Instance struct {
	VMID  string `json:"vm_id"`
	State string `json:"state"`
}

// Image is one image.
type Image struct {
	SHA256 string `json:"sha256"`
	Size   int64  `json:"size_bytes"`
}

// VMDisk is the allocated blocks of one VM's disk.
type VMDisk struct {
	VMID         string `json:"vm_id"`
	AllocatedMiB uint64 `json:"allocated_mib"`
}

// Capacity is the measured capacity of the device.
type Capacity struct {
	CPUCores      int      `json:"cpu_cores"`
	MemoryMiB     uint64   `json:"memory_mib"`
	CPUUsePct     int      `json:"cpu_use_pct"`
	MemoryUsePct  int      `json:"memory_use_pct"`
	LoadMilli     int64    `json:"load_milli"`
	DiskSizeMiB   uint64   `json:"disk_container_size_mib"`
	DiskFreeMiB   uint64   `json:"disk_container_free_mib"`
	DiskGrowthMiB uint64   `json:"disk_container_growth_mib"`
	VMDisks       []VMDisk `json:"vm_disks"`
}

// Health is the launcher's own health.
type Health struct {
	RSSMiB            uint64 `json:"rss_mib"`
	Threads           int    `json:"threads"`
	OpenFiles         int    `json:"open_files"`
	Processes         int    `json:"processes"`
	SpawnsRunning     int    `json:"spawns_running"`
	SpawnsLastMinute  int    `json:"spawns_last_minute"`
	SpawnRefusals     uint64 `json:"spawn_refusals"`
	Deadlines         uint64 `json:"deadlines"`
	WatchdogSnapshots uint64 `json:"watchdog_snapshots"`
}

// Report is the body of POST /v1/device/launcher/report.
type Report struct {
	Schema     string             `json:"schema"`
	Version    string             `json:"version"`
	UptimeS    int64              `json:"uptime_s"`
	MeasuredAt string             `json:"measured_at"`
	Instances  []Instance         `json:"instances"`
	Images     []Image            `json:"images"`
	Capacity   Capacity           `json:"capacity"`
	Health     Health             `json:"health"`
	Running    []string           `json:"running"`
	Evidence   *watchdog.Evidence `json:"evidence"`
}

const mib = 1 << 20

// Build assembles a report; the lists are never null.
func Build(version string, started, now time.Time, instances []state.Instance, images []state.Image, capacity Capacity,
	health Health, running []string, evidence *watchdog.Evidence) Report {
	out := Report{
		Schema:     Schema,
		Version:    version,
		UptimeS:    int64(now.Sub(started) / time.Second),
		MeasuredAt: now.UTC().Format("2006-01-02T15:04:05.000Z"),
		Instances:  []Instance{},
		Images:     []Image{},
		Running:    []string{},
		Evidence:   evidence,
	}
	capacity.VMDisks = []VMDisk{}
	var growth uint64
	for _, instance := range instances {
		out.Instances = append(out.Instances, Instance{VMID: instance.VMID, State: instance.State})
		capacity.VMDisks = append(capacity.VMDisks, VMDisk{VMID: instance.VMID,
			AllocatedMiB: min(instance.AllocatedMiB, MaxMiB)})
		if instance.DiskMiB > instance.AllocatedMiB {
			growth += instance.DiskMiB - instance.AllocatedMiB
		}
	}
	capacity.DiskGrowthMiB = min(growth, MaxMiB)
	for _, image := range images {
		out.Images = append(out.Images, Image{SHA256: image.SHA256, Size: image.Size})
	}
	out.Running = append(out.Running, running...)
	out.Capacity = capacity
	out.Health = health
	if out.UptimeS < 0 {
		out.UptimeS = 0
	}
	return out
}

// MaxMiB is the largest figure in MiB of a report (contracts/launcher/objects.json `$defs/mib`, 16 TiB, the hub's Mib):
// a larger one is reported as MaxMiB, so the report stays within its contract.
const MaxMiB = 16_777_216

// MiB is bytes in whole MiB, at most MaxMiB.
func MiB(bytes uint64) uint64 { return min(bytes/mib, MaxMiB) }

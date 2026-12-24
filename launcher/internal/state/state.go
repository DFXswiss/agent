// Package state reads what the launcher holds from the files Lima and the image store keep, and from nothing else
// (ADR-2020 L5): no database, no journal. After a restart the report is rebuilt from Lima's instance directories and
// the image files alone.
//
// An instance directory of LIMA_HOME named by a hub VM ID (`vm-<8 hex>`) is one VM; its state is the one Lima would
// show: `Running` while the host agent of its `ha.pid` lives, `Stopped` only when its end is confirmed (no pid file,
// or no process of its ID), `Broken` when its lima.yaml or its disk is missing or unreadable, or when its pid file
// cannot be read or names no process ID or a process that is not the launcher's own account's (liveness). Directories
// of other names (Lima's `_config`, `_networks`) are no VM. Every file is read through whole.Read within its bound.
package state

import (
	"errors"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"syscall"

	"github.com/DFXswiss/agent/launcher/internal/host"
	"github.com/DFXswiss/agent/launcher/internal/lima"
	"github.com/DFXswiss/agent/launcher/internal/whole"
)

// The states of the contract.
const (
	Running = "Running"
	Stopped = "Stopped"
	Broken  = "Broken"
)

const (
	// OrderFile is the file the launcher writes into an instance directory at its create: the ID of the start order,
	// so a repeated start of the same order after a restart returns `done` and not `exists`.
	OrderFile = "agent-order"
	// MaxInstances and MaxImages are the bounds of a report.
	MaxInstances = 64
	MaxImages    = 16
	maxYAML      = 1 << 20
	mib          = 1 << 20
	// maxPID and maxOrder bound the reads of a host agent's pid file and of the order file: a process ID or an order
	// ID with its line end takes far less, so a larger file is none of them (whole.ErrInvalid).
	maxPID   = 64
	maxOrder = 64
)

// kill is syscall.Kill, the probe of a host agent; the tests replace it to reach a probe that is refused.
var kill = syscall.Kill

// MaxImageBytes is the largest image of the contract (`size_bytes` of its image, 1 TiB): a larger file of the image
// directory is no image of an order, and the report names none outside its contract.
const MaxImageBytes = int64(1) << 40

var (
	vmPattern  = regexp.MustCompile(`^vm-[0-9a-f]{8}$`)
	shaPattern = regexp.MustCompile(`^[0-9a-f]{64}$`)
)

// DiskNames are the names of an instance's writable disk, the first regular file wins: the pinned Lima 2.3.0 with vz
// keeps one raw `disk`, an older Lima a `diffdisk` beside the `basedisk` of the image (the layout DISK_NAMES of
// src/agent_runner/workvm/shell.py reads for today's runner).
var DiskNames = []string{"disk", "diffdisk"}

// allocated is what the disks of an instance take on the volume: its writable disk and, beside an older one, the
// basedisk; false without a writable disk.
func allocated(dir string) (uint64, bool) {
	for _, name := range DiskNames {
		path := filepath.Join(dir, name)
		if info, err := os.Lstat(path); err != nil || !info.Mode().IsRegular() {
			continue
		}
		disk, _ := host.Allocated(path)
		base, _ := host.Allocated(filepath.Join(dir, "basedisk"))
		return disk + base, true
	}
	return 0, false
}

// Instance is one VM.
type Instance struct {
	VMID  string
	State string
	// AllocatedMiB is what its disks take on the volume; DiskMiB the size its disk may reach.
	AllocatedMiB uint64
	DiskMiB      uint64
	// Order is the ID of the start order that created it ("" when unknown).
	Order string
}

// Image is one image file.
type Image struct {
	SHA256 string
	Size   int64
}

// liveness is the state the host agent's pid file shows: Running while the process of its ID lives; Stopped only when
// the end is confirmed - no pid file, or no process of its ID (ESRCH); Broken when it cannot be established - a pid
// file that cannot be read or is no regular file within maxPID, one that names no positive process ID, a process of
// the ID that belongs to another account (EPERM: the host agent runs as the launcher's own, so the ID was taken by an
// unrelated process) or a probe that failed otherwise. A failed inspection is never taken for a stopped VM.
func liveness(pidFile string) string {
	raw, err := whole.Read(pidFile, maxPID)
	switch {
	case errors.Is(err, fs.ErrNotExist):
		return Stopped
	case err != nil:
		return Broken
	}
	pid, err := strconv.Atoi(strings.TrimSpace(string(raw)))
	if err != nil || pid <= 0 {
		return Broken
	}
	switch err := kill(pid, 0); {
	case err == nil:
		return Running
	case errors.Is(err, syscall.ESRCH):
		return Stopped
	}
	return Broken
}

// ReadInstance reads one instance directory.
func ReadInstance(dir, vmID string) Instance {
	instance := Instance{VMID: vmID, State: Broken}
	if raw, err := whole.Read(filepath.Join(dir, OrderFile), maxOrder); err == nil {
		instance.Order = strings.TrimSpace(string(raw))
	}
	config, err := whole.Read(filepath.Join(dir, "lima.yaml"), maxYAML)
	if err != nil {
		return instance
	}
	if size, ok := lima.DiskGiB(config); ok {
		instance.DiskMiB = uint64(size) * 1024
	}
	disks, ok := allocated(dir)
	if !ok {
		return instance
	}
	instance.AllocatedMiB = disks / mib
	instance.State = liveness(filepath.Join(dir, "ha.pid"))
	return instance
}

// Instances reads every VM of limaHome, sorted by ID, at most MaxInstances.
func Instances(limaHome string) ([]Instance, error) {
	entries, err := os.ReadDir(limaHome)
	if errors.Is(err, os.ErrNotExist) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	var found []Instance
	for _, entry := range entries {
		if entry.IsDir() && vmPattern.MatchString(entry.Name()) && len(found) < MaxInstances {
			found = append(found, ReadInstance(filepath.Join(limaHome, entry.Name()), entry.Name()))
		}
	}
	sort.Slice(found, func(i, j int) bool { return found[i].VMID < found[j].VMID })
	return found, nil
}

// Images reads the image files of dir (one file per SHA-256), sorted, at most MaxImages.
func Images(dir string) ([]Image, error) {
	entries, err := os.ReadDir(dir)
	if errors.Is(err, os.ErrNotExist) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	var found []Image
	for _, entry := range entries {
		if !entry.Type().IsRegular() || !shaPattern.MatchString(entry.Name()) || len(found) >= MaxImages {
			continue
		}
		info, err := entry.Info()
		if err == nil && info.Size() > 0 && info.Size() <= MaxImageBytes {
			found = append(found, Image{SHA256: entry.Name(), Size: info.Size()})
		}
	}
	sort.Slice(found, func(i, j int) bool { return found[i].SHA256 < found[j].SHA256 })
	return found, nil
}

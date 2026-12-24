package state

// L5 (ADR-2020 section 6): a restart rebuilds the report from the instance directories alone.

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"testing"
)

func write(t *testing.T, path, text string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(text), 0o600); err != nil {
		t.Fatal(err)
	}
}

// home lays out what Lima and the image store leave on the disk; nothing of the launcher's own memory.
func home(t *testing.T) (lima, images string) {
	root := t.TempDir()
	lima, images = filepath.Join(root, "lima"), filepath.Join(root, "images")
	// a running VM of the pinned Lima 2.3.0 (one raw `disk`): its host agent lives (this test process stands for it)
	write(t, filepath.Join(lima, "vm-0000000a", "lima.yaml"), "disk: \"40GiB\"\n")
	write(t, filepath.Join(lima, "vm-0000000a", "disk"), strings.Repeat("d", 3<<20))
	write(t, filepath.Join(lima, "vm-0000000a", "ha.pid"), strconv.Itoa(os.Getpid())+"\n")
	write(t, filepath.Join(lima, "vm-0000000a", OrderFile), "0193002d-0000-7000-8000-000000000042\n")
	// a stopped VM: its host agent ended and left its pid file
	dead := exec.Command("true")
	if err := dead.Run(); err != nil {
		t.Fatal(err)
	}
	// of an older Lima's layout: a diffdisk beside the basedisk of the image, both counted
	write(t, filepath.Join(lima, "vm-0000000b", "lima.yaml"), "disk: \"20GiB\"\n")
	write(t, filepath.Join(lima, "vm-0000000b", "diffdisk"), "x")
	write(t, filepath.Join(lima, "vm-0000000b", "basedisk"), strings.Repeat("b", 2<<20))
	write(t, filepath.Join(lima, "vm-0000000b", "ha.pid"), strconv.Itoa(dead.Process.Pid)+"\n")
	// a broken VM: no disk
	write(t, filepath.Join(lima, "vm-0000000c", "lima.yaml"), "disk: \"20GiB\"\n")
	// a broken VM: its `disk` is no file
	write(t, filepath.Join(lima, "vm-0000000d", "lima.yaml"), "disk: \"20GiB\"\n")
	write(t, filepath.Join(lima, "vm-0000000d", "disk", "x"), "x")
	// no VM of the hub: Lima's own directories and other names
	write(t, filepath.Join(lima, "_config", "user"), "key")
	write(t, filepath.Join(lima, "default", "lima.yaml"), "")
	sha := strings.Repeat("ab", 32)
	write(t, filepath.Join(images, sha), "image bytes")
	write(t, filepath.Join(images, ".partial-"+sha), "half")
	write(t, filepath.Join(images, "notes.txt"), "x")
	return lima, images
}

func TestARestartRebuildsTheReportFromTheInstanceDirectoriesAlone(t *testing.T) {
	lima, images := home(t)
	first, err := Instances(lima)
	if err != nil {
		t.Fatal(err)
	}
	// a new process reads the same from the same files
	second, _ := Instances(lima)
	if len(first) != 4 || len(second) != 4 {
		t.Fatalf("instances %v", first)
	}
	want := []struct{ id, state string }{
		{"vm-0000000a", Running}, {"vm-0000000b", Stopped}, {"vm-0000000c", Broken}, {"vm-0000000d", Broken},
	}
	for index, instance := range first {
		if instance.VMID != want[index].id || instance.State != want[index].state || second[index] != instance {
			t.Fatalf("instance %d: %+v", index, instance)
		}
	}
	if first[0].Order != "0193002d-0000-7000-8000-000000000042" || first[0].DiskMiB != 40*1024 || first[0].AllocatedMiB < 2 {
		t.Fatalf("running VM %+v", first[0])
	}
	if first[1].AllocatedMiB < 1 || first[3].AllocatedMiB != 0 {
		t.Fatalf("the allocated space of the older layout %+v, of a disk that is no file %+v", first[1], first[3])
	}
	held, err := Images(images)
	if err != nil || len(held) != 1 || held[0].SHA256 != strings.Repeat("ab", 32) || held[0].Size != 11 {
		t.Fatalf("images %v %v", held, err)
	}
}

// A pid file that names no process ID is no proof of a stopped VM (Broken), a lima.yaml beyond its bound is Broken, and
// homes that are no directory read as such; the report holds at most its bounds.
func TestTheEdgesOfTheInstanceDirectories(t *testing.T) {
	lima := filepath.Join(t.TempDir(), "lima")
	write(t, filepath.Join(lima, "vm-0000000a", "lima.yaml"), "disk: \"x\"\n")
	write(t, filepath.Join(lima, "vm-0000000a", "diffdisk"), "x")
	write(t, filepath.Join(lima, "vm-0000000a", "ha.pid"), "not a number\n")
	write(t, filepath.Join(lima, "vm-0000000b", "lima.yaml"), strings.Repeat("x", maxYAML+1))
	write(t, filepath.Join(lima, "vm-0000000c", "lima.yaml"), "disk: \"1GiB\"\n")
	write(t, filepath.Join(lima, "vm-0000000c", "diffdisk"), "x")
	write(t, filepath.Join(lima, "vm-0000000c", "ha.pid"), "0\n")
	found, _ := Instances(lima)
	if found[0].State != Broken || found[0].DiskMiB != 0 || found[1].State != Broken || found[2].State != Broken {
		t.Fatalf("%+v", found)
	}
	for i := 0; i < MaxInstances+3; i++ {
		os.MkdirAll(filepath.Join(lima, fmt.Sprintf("vm-%08x", 0x100+i)), 0o700)
	}
	if found, _ := Instances(lima); len(found) != MaxInstances {
		t.Fatalf("%d instances", len(found))
	}
	images := filepath.Join(t.TempDir(), "images")
	for i := 0; i < MaxImages+3; i++ {
		write(t, filepath.Join(images, fmt.Sprintf("%064x", i)), "x")
	}
	write(t, filepath.Join(images, strings.Repeat("e", 64)+"x"), "no digest")
	os.MkdirAll(filepath.Join(images, strings.Repeat("f", 64)), 0o700)
	write(t, filepath.Join(images, "x", "y"), "")
	held, _ := Images(images)
	if len(held) != MaxImages {
		t.Fatalf("%d images", len(held))
	}
	empty := filepath.Join(t.TempDir(), "empty")
	write(t, filepath.Join(empty, strings.Repeat("0", 64)), "")
	if held, _ := Images(empty); len(held) != 0 {
		t.Fatal("an empty image file was taken")
	}
	// a file beyond the contract's image (sparse, it takes no room) is no image of an order
	large := filepath.Join(t.TempDir(), "large")
	write(t, filepath.Join(large, strings.Repeat("1", 64)), "x")
	if err := os.Truncate(filepath.Join(large, strings.Repeat("1", 64)), MaxImageBytes+1); err != nil {
		t.Fatal(err)
	}
	if held, _ := Images(large); len(held) != 0 {
		t.Fatalf("a file beyond the contract's image was taken: %+v", held)
	}
	file := filepath.Join(t.TempDir(), "a-file")
	write(t, file, "x")
	if _, err := Instances(file); err == nil {
		t.Fatal("a home that is a file")
	}
	if _, err := Images(file); err == nil {
		t.Fatal("an image directory that is a file")
	}
}

// Only a confirmed end is Stopped: no pid file, or a pid file whose process ended (stale). A pid file that cannot be
// read as one - beyond its bound, a link, a directory, a FIFO - one that names no process ID, and a probe the kernel
// refuses (a process of another account took the ID) are Broken, never Stopped. A lima.yaml or an order file that is a
// link, beyond its bound or no regular file is not read: the instance is Broken, and its order unknown.
func TestOnlyAConfirmedEndIsAStoppedVM(t *testing.T) {
	lima := t.TempDir()
	dead := exec.Command("true")
	if err := dead.Run(); err != nil {
		t.Fatal(err)
	}
	instance := func(t *testing.T, name string) string {
		t.Helper()
		dir := filepath.Join(lima, name)
		write(t, filepath.Join(dir, "lima.yaml"), "disk: \"1GiB\"\n")
		write(t, filepath.Join(dir, "disk"), "x")
		return dir
	}
	instance(t, "vm-00000001")
	write(t, filepath.Join(instance(t, "vm-00000002"), "ha.pid"), strconv.Itoa(dead.Process.Pid)+"\n")
	write(t, filepath.Join(instance(t, "vm-00000003"), "ha.pid"), strings.Repeat("1", maxPID+1))
	if err := os.Symlink(filepath.Join(lima, "vm-00000002", "ha.pid"), filepath.Join(instance(t, "vm-00000004"), "ha.pid")); err != nil {
		t.Fatal(err)
	}
	write(t, filepath.Join(instance(t, "vm-00000005"), "ha.pid", "x"), "x")
	if err := syscall.Mkfifo(filepath.Join(instance(t, "vm-00000006"), "ha.pid"), 0o600); err != nil {
		t.Fatal(err)
	}
	write(t, filepath.Join(instance(t, "vm-00000007"), "ha.pid"), "-4\n")
	write(t, filepath.Join(instance(t, "vm-00000008"), "ha.pid"), strconv.Itoa(os.Getpid())+"\n")
	refused := instance(t, "vm-00000009")
	write(t, filepath.Join(refused, "ha.pid"), strconv.Itoa(os.Getpid())+"\n")
	linked := filepath.Join(lima, "vm-0000000a")
	write(t, filepath.Join(linked, "disk"), "x")
	write(t, filepath.Join(linked, OrderFile), strings.Repeat("0", maxOrder+1))
	if err := os.Symlink(filepath.Join(refused, "lima.yaml"), filepath.Join(linked, "lima.yaml")); err != nil {
		t.Fatal(err)
	}
	want := []string{Stopped, Stopped, Broken, Broken, Broken, Broken, Broken, Running}
	for index, state := range want {
		name := fmt.Sprintf("vm-%08x", index+1)
		if got := ReadInstance(filepath.Join(lima, name), name); got.State != state {
			t.Fatalf("%s: %+v, want %s", name, got, state)
		}
	}
	t.Cleanup(func() { kill = syscall.Kill })
	kill = func(int, syscall.Signal) error { return syscall.EPERM }
	if got := ReadInstance(refused, "vm-00000009"); got.State != Broken {
		t.Fatalf("a probe the kernel refused gave %+v", got)
	}
	if got := ReadInstance(linked, "vm-0000000a"); got.State != Broken || got.Order != "" {
		t.Fatalf("a linked lima.yaml or an oversized order file gave %+v", got)
	}
}

func TestAMissingHomeHoldsNothing(t *testing.T) {
	instances, err := Instances(filepath.Join(t.TempDir(), "none"))
	held, err2 := Images(filepath.Join(t.TempDir(), "none"))
	if err != nil || err2 != nil || len(instances) != 0 || len(held) != 0 {
		t.Fatal("a missing home must read as empty")
	}
}

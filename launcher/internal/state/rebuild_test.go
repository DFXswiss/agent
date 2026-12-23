package state

// L5 (ADR-2020 section 6): a restart rebuilds the report from the instance directories alone.

import (
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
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
	// a running VM: its host agent lives (this test process stands for it)
	write(t, filepath.Join(lima, "vm-0000000a", "lima.yaml"), "disk: \"40GiB\"\n")
	write(t, filepath.Join(lima, "vm-0000000a", "diffdisk"), strings.Repeat("d", 3<<20))
	write(t, filepath.Join(lima, "vm-0000000a", "ha.pid"), strconv.Itoa(os.Getpid())+"\n")
	write(t, filepath.Join(lima, "vm-0000000a", OrderFile), "0193002d-0000-7000-8000-000000000042\n")
	// a stopped VM: its host agent ended and left its pid file
	dead := exec.Command("true")
	if err := dead.Run(); err != nil {
		t.Fatal(err)
	}
	write(t, filepath.Join(lima, "vm-0000000b", "lima.yaml"), "disk: \"20GiB\"\n")
	write(t, filepath.Join(lima, "vm-0000000b", "diffdisk"), "x")
	write(t, filepath.Join(lima, "vm-0000000b", "ha.pid"), strconv.Itoa(dead.Process.Pid)+"\n")
	// a broken VM: no disk
	write(t, filepath.Join(lima, "vm-0000000c", "lima.yaml"), "disk: \"20GiB\"\n")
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
	if len(first) != 3 || len(second) != 3 {
		t.Fatalf("instances %v", first)
	}
	want := []struct{ id, state string }{{"vm-0000000a", Running}, {"vm-0000000b", Stopped}, {"vm-0000000c", Broken}}
	for index, instance := range first {
		if instance.VMID != want[index].id || instance.State != want[index].state || second[index] != instance {
			t.Fatalf("instance %d: %+v", index, instance)
		}
	}
	if first[0].Order != "0193002d-0000-7000-8000-000000000042" || first[0].DiskMiB != 40*1024 || first[0].AllocatedMiB < 2 {
		t.Fatalf("running VM %+v", first[0])
	}
	held, err := Images(images)
	if err != nil || len(held) != 1 || held[0].SHA256 != strings.Repeat("ab", 32) || held[0].Size != 11 {
		t.Fatalf("images %v %v", held, err)
	}
}

func TestAMissingHomeHoldsNothing(t *testing.T) {
	instances, err := Instances(filepath.Join(t.TempDir(), "none"))
	held, err2 := Images(filepath.Join(t.TempDir(), "none"))
	if err != nil || err2 != nil || len(instances) != 0 || len(held) != 0 {
		t.Fatal("a missing home must read as empty")
	}
}

package whole

// L5 (ADR-2020): a file of the launcher's own is replaced whole or not at all, also when the replacement is cut short.

import (
	"errors"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"
)

// names are the entries of dir.
func names(t *testing.T, dir string) []string {
	t.Helper()
	entries, err := os.ReadDir(dir)
	if err != nil {
		t.Fatal(err)
	}
	var found []string
	for _, entry := range entries {
		found = append(found, entry.Name())
	}
	return found
}

func TestAWriteReplacesTheFileWholeAndLeavesNoTemporaryFile(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "agent-order")
	for _, text := range []string{"0193002d-0000-7000-8000-000000000001\n", "0193002d-0000-7000-8000-000000000002\n"} {
		if err := Write(path, []byte(text)); err != nil {
			t.Fatal(err)
		}
		raw, err := os.ReadFile(path)
		if err != nil || string(raw) != text {
			t.Fatalf("the file holds %q (%v), not %q", raw, err, text)
		}
	}
	info, err := os.Stat(path)
	if err != nil || info.Mode().Perm() != 0o600 {
		t.Fatalf("the file's mode is %v (%v)", info, err)
	}
	if got := names(t, dir); strings.Join(got, " ") != "agent-order" {
		t.Fatalf("files left: %v", got)
	}
	if err := Write(filepath.Join(dir, "missing", "x"), []byte("x")); err == nil {
		t.Fatal("a write into a missing directory passed")
	}
}

// A replacement whose last step fails keeps the previous complete file and leaves no temporary file.
func TestAReplacementThatFailsKeepsThePreviousFile(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "call-123.group")
	if err := Write(path, []byte("123 1.0\n")); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { rename = os.Rename })
	rename = func(string, string) error { return errors.New("rename: input/output error") }
	if err := Write(path, []byte("456 2.0\n")); err == nil {
		t.Fatal("a replacement whose rename failed passed")
	}
	raw, err := os.ReadFile(path)
	if err != nil || string(raw) != "123 1.0\n" {
		t.Fatalf("the previous file became %q (%v)", raw, err)
	}
	if got := names(t, dir); strings.Join(got, " ") != "call-123.group" {
		t.Fatalf("files left: %v", got)
	}
}

// A launcher that ended in the middle of a replacement left its partial temporary file beside the previous complete
// file: the next start removes the temporary file and keeps the previous one and every other file.
func TestCleanRemovesWhatAnInterruptedReplacementLeft(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "agent-order")
	if err := Write(path, []byte("0193002d-0000-7000-8000-000000000001\n")); err != nil {
		t.Fatal(err)
	}
	left := filepath.Join(dir, TempPrefix+"agent-order-4711")
	if err := os.WriteFile(left, []byte("0193002d-00"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "lima.yaml"), []byte("x"), 0o600); err != nil {
		t.Fatal(err)
	}
	if removed := Clean(dir); removed != 1 {
		t.Fatalf("%d removed", removed)
	}
	if got := names(t, dir); strings.Join(got, " ") != "agent-order lima.yaml" {
		t.Fatalf("files left: %v", got)
	}
	raw, err := os.ReadFile(path)
	if err != nil || string(raw) != "0193002d-0000-7000-8000-000000000001\n" {
		t.Fatalf("the previous file became %q (%v)", raw, err)
	}
	if Clean(filepath.Join(dir, "missing")) != 0 {
		t.Fatal("a missing directory holds no temporary file")
	}
}

// A read takes a regular file within its bound whole; a missing file is fs.ErrNotExist, and a file beyond the bound, a
// link (also to a valid file), a directory and a FIFO with no writer are ErrInvalid, the FIFO without blocking.
func TestAReadTakesOnlyARegularFileWithinItsBound(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "ha.pid")
	if err := os.WriteFile(path, []byte("4711\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if raw, err := Read(path, 5); err != nil || string(raw) != "4711\n" {
		t.Fatalf("a file of its bound read %q (%v)", raw, err)
	}
	if _, err := Read(filepath.Join(dir, "missing"), 5); !errors.Is(err, fs.ErrNotExist) || errors.Is(err, ErrInvalid) {
		t.Fatalf("a missing file gave %v", err)
	}
	if err := os.Symlink(path, filepath.Join(dir, "link")); err != nil {
		t.Fatal(err)
	}
	if err := syscall.Mkfifo(filepath.Join(dir, "fifo"), 0o600); err != nil {
		t.Fatal(err)
	}
	for _, c := range []struct {
		name  string
		limit int64
	}{{"ha.pid", 4}, {"link", 64}, {".", 64}, {"fifo", 64}} {
		start := time.Now()
		if raw, err := Read(filepath.Join(dir, c.name), c.limit); !errors.Is(err, ErrInvalid) || raw != nil {
			t.Fatalf("%s gave %q, %v", c.name, raw, err)
		}
		if elapsed := time.Since(start); elapsed > time.Second {
			t.Fatalf("the read of %s took %v", c.name, elapsed)
		}
	}
}

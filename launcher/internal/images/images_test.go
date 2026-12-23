package images

// D-2020-8 (ADR-2020 section 3 point 1): the image is fetched from the order's address when missing and checked by
// its size and SHA-256 before use; one fetch per digest at a time.

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

const address = "https://executor.example/archive/v1/images/x"

func store(t *testing.T, body []byte, free uint64) (*Store, *atomic.Int32) {
	t.Helper()
	var fetches atomic.Int32
	return &Store{
		Dir:  t.TempDir(),
		Free: func(string) (uint64, error) { return free, nil },
		Fetch: func(_ context.Context, from string, out io.Writer, limit int64, timeout time.Duration) (int64, error) {
			fetches.Add(1)
			if timeout <= 0 || limit <= 0 || from != address {
				return 0, errors.New("no deadline, bound or address")
			}
			n, err := out.Write(body)
			return int64(n), err
		},
	}, &fetches
}

func sum(body []byte) string {
	digest := sha256.Sum256(body)
	return hex.EncodeToString(digest[:])
}

func TestAMissingImageIsFetchedCheckedAndThenReused(t *testing.T) {
	body := []byte("the image")
	s, fetches := store(t, body, 1<<40)
	path, err := s.Ensure(context.Background(), sum(body), int64(len(body)), address, time.Minute)
	if err != nil || path != s.Path(sum(body)) || fetches.Load() != 1 {
		t.Fatalf("%s %v %d", path, err, fetches.Load())
	}
	// a held image needs no address and is not fetched again
	if _, err := s.Ensure(context.Background(), sum(body), int64(len(body)), "", time.Minute); err != nil || fetches.Load() != 1 {
		t.Fatalf("a held image was fetched again: %v", err)
	}
	// a held file whose bytes changed is fetched anew
	os.WriteFile(path, []byte("changed!!"), 0o600)
	if _, err := s.Ensure(context.Background(), sum(body), int64(len(body)), address, time.Minute); err != nil || fetches.Load() != 2 {
		t.Fatalf("a changed image was used: %v %d", err, fetches.Load())
	}
	if err := s.Delete(sum(body)); err != nil || !errors.Is(s.Delete(sum(body)), ErrNotFound) {
		t.Fatal("delete")
	}
}

func TestAnImageTheLauncherDoesNotHoldNeedsTheOrdersAddress(t *testing.T) {
	s, fetches := store(t, []byte("x"), 1<<40)
	if _, err := s.Ensure(context.Background(), sum([]byte("x")), 1, "", time.Minute); !errors.Is(err, ErrFetch) || fetches.Load() != 0 {
		t.Fatalf("an order without an address gave %v", err)
	}
}

func TestAWrongImageIsRefusedAndLeavesNoFile(t *testing.T) {
	s, _ := store(t, []byte("other bytes"), 1<<40)
	want := sum([]byte("the image"))
	if _, err := s.Ensure(context.Background(), want, 11, address, time.Minute); !errors.Is(err, ErrDigest) {
		t.Fatalf("a wrong image gave %v", err)
	}
	if _, err := s.Ensure(context.Background(), sum([]byte("other bytes")), 12, address, time.Minute); !errors.Is(err, ErrDigest) {
		t.Fatalf("a short image gave %v", err)
	}
	entries, _ := os.ReadDir(s.Dir)
	if len(entries) != 0 {
		t.Fatalf("files left: %v", entries)
	}
}

func TestNoRoomIsTheFaultDiskAndAFailedFetchImageFetch(t *testing.T) {
	s, fetches := store(t, []byte("x"), Reserve)
	if _, err := s.Ensure(context.Background(), sum([]byte("x")), 1, address, time.Minute); !errors.Is(err, ErrDisk) || fetches.Load() != 0 {
		t.Fatalf("no room gave %v", err)
	}
	s.Free = func(string) (uint64, error) { return 1 << 40, nil }
	s.Fetch = func(context.Context, string, io.Writer, int64, time.Duration) (int64, error) {
		return 0, errors.New("executor: i/o timeout")
	}
	if _, err := s.Ensure(context.Background(), sum([]byte("x")), 1, address, time.Minute); !errors.Is(err, ErrFetch) {
		t.Fatalf("a failed fetch gave %v", err)
	}
}

// Two starts of one image at once: one fetch, each waits for the other, both get the checked image, and no partial
// file of one fetch can be taken by the other.
func TestTwoConcurrentStartsOfOneImageFetchItOnceAndBothGetIt(t *testing.T) {
	body := []byte(strings.Repeat("image bytes ", 50000))
	s, fetches := store(t, nil, 1<<40)
	s.Fetch = func(_ context.Context, _ string, out io.Writer, _ int64, _ time.Duration) (int64, error) {
		fetches.Add(1)
		var written int64
		for start := 0; start < len(body); start += 4096 {
			end := min(start+4096, len(body))
			n, err := out.Write(body[start:end])
			written += int64(n)
			if err != nil {
				return written, err
			}
			time.Sleep(time.Millisecond)
		}
		return written, nil
	}
	var wg sync.WaitGroup
	paths, errs := make([]string, 2), make([]error, 2)
	for i := 0; i < 2; i++ {
		wg.Add(1)
		go func(i int) {
			defer wg.Done()
			paths[i], errs[i] = s.Ensure(context.Background(), sum(body), int64(len(body)), address, time.Minute)
		}(i)
	}
	wg.Wait()
	if errs[0] != nil || errs[1] != nil || paths[0] != paths[1] || fetches.Load() != 1 {
		t.Fatalf("%v %v %d fetches", errs[0], errs[1], fetches.Load())
	}
	data, _ := os.ReadFile(paths[0])
	if sum(data) != sum(body) {
		t.Fatal("the image on the disk is not the image")
	}
	entries, _ := os.ReadDir(s.Dir)
	if len(entries) != 1 {
		t.Fatalf("files left: %v", entries)
	}
}

func TestAWaitForAnotherFetchEndsWithTheDeadline(t *testing.T) {
	s, _ := store(t, nil, 1<<40)
	release, _ := s.lock(context.Background(), "a")
	defer release()
	start := time.Now()
	if _, err := s.Ensure(context.Background(), "a", 1, address, 100*time.Millisecond); !errors.Is(err, ErrFetch) {
		t.Fatalf("%v", err)
	}
	if time.Since(start) > 2*time.Second {
		t.Fatal("the wait outlived its deadline")
	}
}

// Every step of a fetch that fails leaves no image: the temporary file, its sync, the read of the bytes on the disk,
// the rename, and the image changed under its name right after the rename.
func TestEveryFailedStepOfAFetchLeavesNoImage(t *testing.T) {
	body := []byte("the image")
	cases := []struct {
		name  string
		setup func(s *Store)
		want  error
	}{
		{"no temporary file", func(s *Store) { s.Dir = filepath.Join(s.Dir, "missing") }, ErrFetch},
		{"sync", func(s *Store) { s.syncFile = func(*os.File) error { return errors.New("i/o error") } }, ErrFetch},
		{"read back", func(s *Store) {
			s.syncFile = func(file *os.File) error { return os.Remove(file.Name()) }
		}, ErrFetch},
		{"rename", func(s *Store) { s.rename = func(string, string) error { return errors.New("cross-device") } }, ErrFetch},
		{"changed after the rename", func(s *Store) {
			s.rename = func(from, to string) error {
				if err := os.Rename(from, to); err != nil {
					return err
				}
				return os.WriteFile(to, []byte("other one"), 0o600)
			}
		}, ErrDigest},
	}
	for _, c := range cases {
		s, _ := store(t, body, 1<<40)
		c.setup(s)
		if _, err := s.Ensure(context.Background(), sum(body), int64(len(body)), address, time.Minute); !errors.Is(err, c.want) {
			t.Errorf("%s: %v", c.name, err)
		}
		if _, err := os.Stat(s.Path(sum(body))); err == nil {
			t.Errorf("%s: an image was left", c.name)
		}
	}
}

func TestTheFreeSpaceTheDirectorySyncAndAFailedDelete(t *testing.T) {
	dir := t.TempDir()
	if free, err := freeSpace(dir); err != nil || free == 0 {
		t.Fatalf("%d %v", free, err)
	}
	syncDir(dir)
	syncDir(filepath.Join(dir, "missing"))
	s, _ := store(t, nil, 1<<40)
	// an image path that is a directory with content cannot be removed: no not_found, the error itself
	os.MkdirAll(filepath.Join(s.Path("a"), "x"), 0o700)
	if err := s.Delete("a"); err == nil || errors.Is(err, ErrNotFound) {
		t.Fatalf("%v", err)
	}
}

func TestCleanRemovesPartialDownloads(t *testing.T) {
	s, _ := store(t, nil, 0)
	os.WriteFile(filepath.Join(s.Dir, partial+"abc-123"), []byte("x"), 0o600)
	os.WriteFile(filepath.Join(s.Dir, "keep"), []byte("x"), 0o600)
	s.Clean()
	entries, _ := os.ReadDir(s.Dir)
	if len(entries) != 1 || entries[0].Name() != "keep" {
		t.Fatalf("entries %v", entries)
	}
}

package images

// D-2020-8 (ADR-2020 section 3 point 1): the image is fetched when missing and checked by its SHA-256 before use.

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"io"
	"os"
	"path/filepath"
	"testing"
	"time"
)

func store(t *testing.T, body []byte, free uint64) (*Store, *int) {
	t.Helper()
	fetches := 0
	return &Store{
		Dir:  t.TempDir(),
		Free: func(string) (uint64, error) { return free, nil },
		Download: func(_ context.Context, _ string, out io.Writer, limit int64, timeout time.Duration) (int64, error) {
			fetches++
			if timeout <= 0 || limit <= 0 {
				return 0, errors.New("no deadline or bound")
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
	path, err := s.Ensure(context.Background(), sum(body), int64(len(body)), time.Minute)
	if err != nil || path != s.Path(sum(body)) || *fetches != 1 {
		t.Fatalf("%s %v %d", path, err, *fetches)
	}
	if _, err := s.Ensure(context.Background(), sum(body), int64(len(body)), time.Minute); err != nil || *fetches != 1 {
		t.Fatalf("a held image was fetched again: %v", err)
	}
	// a held file whose bytes changed is fetched anew
	os.WriteFile(path, []byte("changed!!"), 0o600)
	if _, err := s.Ensure(context.Background(), sum(body), int64(len(body)), time.Minute); err != nil || *fetches != 2 {
		t.Fatalf("a changed image was used: %v %d", err, *fetches)
	}
	if err := s.Delete(sum(body)); err != nil || !errors.Is(s.Delete(sum(body)), ErrNotFound) {
		t.Fatal("delete")
	}
}

func TestAWrongImageIsRefusedAndLeavesNoFile(t *testing.T) {
	s, _ := store(t, []byte("other bytes"), 1<<40)
	want := sum([]byte("the image"))
	if _, err := s.Ensure(context.Background(), want, 11, time.Minute); !errors.Is(err, ErrDigest) {
		t.Fatalf("a wrong image gave %v", err)
	}
	entries, _ := os.ReadDir(s.Dir)
	if len(entries) != 0 {
		t.Fatalf("files left: %v", entries)
	}
}

func TestNoRoomIsTheFaultDiskAndAFailedFetchImageFetch(t *testing.T) {
	s, fetches := store(t, []byte("x"), Reserve)
	if _, err := s.Ensure(context.Background(), sum([]byte("x")), 1, time.Minute); !errors.Is(err, ErrDisk) || *fetches != 0 {
		t.Fatalf("no room gave %v", err)
	}
	s.Free = func(string) (uint64, error) { return 1 << 40, nil }
	s.Download = func(context.Context, string, io.Writer, int64, time.Duration) (int64, error) {
		return 0, errors.New("hub: i/o timeout")
	}
	if _, err := s.Ensure(context.Background(), sum([]byte("x")), 1, time.Minute); !errors.Is(err, ErrFetch) {
		t.Fatalf("a failed fetch gave %v", err)
	}
}

func TestCleanRemovesPartialDownloads(t *testing.T) {
	s, _ := store(t, nil, 0)
	os.WriteFile(filepath.Join(s.Dir, partial+"abc"), []byte("x"), 0o600)
	os.WriteFile(filepath.Join(s.Dir, "keep"), []byte("x"), 0o600)
	s.Clean()
	entries, _ := os.ReadDir(s.Dir)
	if len(entries) != 1 || entries[0].Name() != "keep" {
		t.Fatalf("entries %v", entries)
	}
}

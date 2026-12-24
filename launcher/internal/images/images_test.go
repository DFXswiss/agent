package images

// D-2020-8 (ADR-2020 section 3 point 1): the image is fetched from the order's address when missing and checked by
// its size and SHA-256 before use; one fetch per digest at a time; a delete never removes an image a start uses.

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

// orderReserve is the reserve the tests' start orders name (reserve_gib, order data as the hub names it); the store has
// no reserve of its own.
const orderReserve = uint64(3) << 30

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

// ensure is Ensure with the reserve of the tests' orders and the image let go at once (a start whose create read it).
func ensure(s *Store, sha string, size int64, from string, timeout time.Duration) (string, error) {
	path, release, err := s.Ensure(context.Background(), sha, size, orderReserve, from, timeout)
	if release != nil {
		release()
	}
	return path, err
}

func TestAMissingImageIsFetchedCheckedAndThenReused(t *testing.T) {
	body := []byte("the image")
	s, fetches := store(t, body, 1<<40)
	path, err := ensure(s, sum(body), int64(len(body)), address, time.Minute)
	if err != nil || path != s.Path(sum(body)) || fetches.Load() != 1 {
		t.Fatalf("%s %v %d", path, err, fetches.Load())
	}
	// a held image needs no address and is not fetched again
	if _, err := ensure(s, sum(body), int64(len(body)), "", time.Minute); err != nil || fetches.Load() != 1 {
		t.Fatalf("a held image was fetched again: %v", err)
	}
	// a held file whose bytes changed is fetched anew
	os.WriteFile(path, []byte("changed!!"), 0o600)
	if _, err := ensure(s, sum(body), int64(len(body)), address, time.Minute); err != nil || fetches.Load() != 2 {
		t.Fatalf("a changed image was used: %v %d", err, fetches.Load())
	}
	ctx := context.Background()
	if err := s.Delete(ctx, sum(body)); err != nil || !errors.Is(s.Delete(ctx, sum(body)), ErrNotFound) {
		t.Fatal("delete")
	}
	if s.Tracked() != 0 || s.Reserved() != 0 {
		t.Fatalf("%d digests tracked, %d bytes reserved after the last use", s.Tracked(), s.Reserved())
	}
}

func TestAnImageTheLauncherDoesNotHoldNeedsTheOrdersAddress(t *testing.T) {
	s, fetches := store(t, []byte("x"), 1<<40)
	if _, err := ensure(s, sum([]byte("x")), 1, "", time.Minute); !errors.Is(err, ErrFetch) || fetches.Load() != 0 {
		t.Fatalf("an order without an address gave %v", err)
	}
}

func TestAWrongImageIsRefusedAndLeavesNoFile(t *testing.T) {
	s, _ := store(t, []byte("other bytes"), 1<<40)
	want := sum([]byte("the image"))
	if _, err := ensure(s, want, 11, address, time.Minute); !errors.Is(err, ErrDigest) {
		t.Fatalf("a wrong image gave %v", err)
	}
	if _, err := ensure(s, sum([]byte("other bytes")), 12, address, time.Minute); !errors.Is(err, ErrDigest) {
		t.Fatalf("a short image gave %v", err)
	}
	entries, _ := os.ReadDir(s.Dir)
	if len(entries) != 0 {
		t.Fatalf("files left: %v", entries)
	}
}

// The room a fetch must leave free is the reserve its start order names, to the byte: one byte less refuses the fetch
// ErrDisk, the reserve exactly admits it, and two orders that name different reserves are judged each by its own.
func TestTheReserveIsTheOneTheOrderNames(t *testing.T) {
	body := []byte("the image")
	size := uint64(len(body))
	for _, reserve := range []uint64{1 << 30, 5 << 30} {
		s, fetches := store(t, body, reserve+size)
		if _, _, err := s.Ensure(context.Background(), sum(body), int64(len(body)), reserve+1, address, time.Minute); !errors.Is(err, ErrDisk) || fetches.Load() != 0 {
			t.Fatalf("a reserve one byte above the room gave %v", err)
		}
		path, release, err := s.Ensure(context.Background(), sum(body), int64(len(body)), reserve, address, time.Minute)
		if err != nil || path != s.Path(sum(body)) || fetches.Load() != 1 {
			t.Fatalf("a reserve of exactly the room left gave %v", err)
		}
		release()
	}
}

func TestNoRoomIsTheFaultDiskAndAFailedFetchImageFetch(t *testing.T) {
	s, fetches := store(t, []byte("x"), orderReserve)
	if _, err := ensure(s, sum([]byte("x")), 1, address, time.Minute); !errors.Is(err, ErrDisk) || fetches.Load() != 0 {
		t.Fatalf("no room gave %v", err)
	}
	s.Free = func(string) (uint64, error) { return 0, errors.New("statfs refused") }
	if _, err := ensure(s, sum([]byte("x")), 1, address, time.Minute); !errors.Is(err, ErrDisk) {
		t.Fatalf("an unreadable volume gave %v", err)
	}
	s.Free = func(string) (uint64, error) { return 1 << 40, nil }
	s.Fetch = func(context.Context, string, io.Writer, int64, time.Duration) (int64, error) {
		return 0, errors.New("executor: i/o timeout")
	}
	if _, err := ensure(s, sum([]byte("x")), 1, address, time.Minute); !errors.Is(err, ErrFetch) {
		t.Fatalf("a failed fetch gave %v", err)
	}
	if s.Reserved() != 0 {
		t.Fatalf("a failed fetch kept %d bytes reserved", s.Reserved())
	}
}

// Two starts of one image at once: one fetch, each waits for the other's check, both get the checked image and hold it
// side by side, and no partial file of one fetch can be taken by the other.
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
	paths, errs, releases := make([]string, 2), make([]error, 2), make([]func(), 2)
	for i := 0; i < 2; i++ {
		wg.Add(1)
		go func(i int) {
			defer wg.Done()
			paths[i], releases[i], errs[i] = s.Ensure(context.Background(), sum(body), int64(len(body)), orderReserve, address, time.Minute)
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
	releases[0]()
	releases[1]()
	releases[1]() // a second release changes nothing
	if s.Tracked() != 0 {
		t.Fatalf("%d digests tracked after both starts let go", s.Tracked())
	}
}

func TestAWaitForAnotherFetchEndsWithTheDeadline(t *testing.T) {
	s, _ := store(t, nil, 1<<40)
	_, release, _ := s.lock(context.Background(), "a")
	defer release()
	start := time.Now()
	if _, err := ensure(s, "a", 1, address, 100*time.Millisecond); !errors.Is(err, ErrDeadline) || !errors.Is(err, ErrFetch) {
		t.Fatalf("%v", err)
	}
	if time.Since(start) > 2*time.Second {
		t.Fatal("the wait outlived its deadline")
	}
}

// A fetch that its own deadline cuts short while the order's context lives on is ErrDeadline (the fault deadline), not
// only ErrFetch, and keeps the identity of the step's error; a fetch that fails before its deadline stays ErrFetch.
func TestAFetchItsDeadlineCutShortIsTheDeadline(t *testing.T) {
	s, _ := store(t, nil, 1<<40)
	s.Fetch = func(ctx context.Context, _ string, _ io.Writer, _ int64, _ time.Duration) (int64, error) {
		<-ctx.Done()
		return 0, ctx.Err()
	}
	order, cancel := context.WithCancel(context.Background())
	defer cancel()
	_, _, err := s.Ensure(order, sum([]byte("x")), 1, orderReserve, address, 100*time.Millisecond)
	if !errors.Is(err, ErrDeadline) || !errors.Is(err, ErrFetch) || !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("a fetch cut short by its deadline gave %v", err)
	}
	if order.Err() != nil {
		t.Fatal("the order's context ended")
	}
	if s.Reserved() != 0 || s.Tracked() != 0 {
		t.Fatalf("%d bytes reserved, %d digests tracked", s.Reserved(), s.Tracked())
	}
	s.Fetch = func(context.Context, string, io.Writer, int64, time.Duration) (int64, error) {
		return 0, errors.New("executor: connection reset")
	}
	if _, err := ensure(s, sum([]byte("x")), 1, address, time.Minute); !errors.Is(err, ErrFetch) || errors.Is(err, ErrDeadline) {
		t.Fatalf("a fetch that failed before its deadline gave %v", err)
	}
}

// otherBytes is a reading of a file whose bytes are not the image's (a held file that changed on the disk).
func otherBytes(_ context.Context, _ string) (string, int64, error) {
	return sum([]byte("other bytes")), int64(len("the image")), nil
}

// failingRead is a reading of the disk that failed for another reason than the deadline.
func failingRead(context.Context, string) (string, int64, error) {
	return "", 0, errors.New("read: input/output error")
}

// Two overlapping starts of one image: the first holds the checked file for its create. A second whose check proves
// nothing against the file - a read that fails, or the order's SHA-256 with another size - fails at once and leaves the
// file as it is. A second whose check finds other bytes never replaces the file while the first holds it: it waits
// within its deadline and fails ErrDeadline; once the first let go, it replaces the file with a checked fetch.
func TestAStartWhoseCheckFailedNeverRemovesAnImageAnotherStartHolds(t *testing.T) {
	body := []byte("the image")
	s, fetches := store(t, body, 1<<40)
	path, release, err := s.Ensure(context.Background(), sum(body), int64(len(body)), orderReserve, address, time.Minute)
	if err != nil {
		t.Fatal(err)
	}
	for _, c := range []struct {
		name    string
		size    int64
		measure func(ctx context.Context, path string) (string, int64, error)
		timeout time.Duration
		want    error
	}{
		{"another size", int64(len(body)) + 1, nil, time.Minute, ErrDigest},
		{"a failed read", int64(len(body)), failingRead, time.Minute, ErrFetch},
		{"other bytes", int64(len(body)), otherBytes, 150 * time.Millisecond, ErrDeadline},
	} {
		s.measure = c.measure
		_, _, err := s.Ensure(context.Background(), sum(body), c.size, orderReserve, address, c.timeout)
		if !errors.Is(err, c.want) || (c.want != ErrDeadline && errors.Is(err, ErrDeadline)) {
			t.Fatalf("%s: the second start gave %v", c.name, err)
		}
		data, readErr := os.ReadFile(path)
		if readErr != nil || sum(data) != sum(body) || fetches.Load() != 1 {
			t.Fatalf("%s: the held image was removed or replaced: %v, %d fetches", c.name, readErr, fetches.Load())
		}
	}
	// the next reading of the held file finds other bytes once; the readings of the fetch after it are the disk's
	var reads atomic.Int32
	s.measure = func(ctx context.Context, path string) (string, int64, error) {
		if reads.Add(1) == 1 {
			return otherBytes(ctx, path)
		}
		return digestOf(ctx, path)
	}
	done := make(chan error, 1)
	go func() {
		_, err := ensure(s, sum(body), int64(len(body)), address, time.Minute)
		done <- err
	}()
	select {
	case err := <-done:
		t.Fatalf("the second start ended while the first held the image: %v", err)
	case <-time.After(100 * time.Millisecond):
	}
	release()
	// the first let go: the second fetches the image and renames the checked bytes over the file
	if err := <-done; err != nil {
		t.Fatalf("the second start after the first let go: %v", err)
	}
	if fetches.Load() != 2 {
		t.Fatalf("%d fetches", fetches.Load())
	}
}

// A read of a held image that fails for another reason than the deadline while no start holds it: the image may well
// be valid, so it stays, nothing is fetched and the start fails ErrFetch at once. A held image with the order's SHA-256
// and another size stays as well: the order is inconsistent, and the start fails ErrDigest.
func TestAnInconclusiveCheckKeepsTheHeldImage(t *testing.T) {
	body := []byte("the image")
	s, fetches := store(t, body, 1<<40)
	if _, err := ensure(s, sum(body), int64(len(body)), address, time.Minute); err != nil {
		t.Fatal(err)
	}
	for _, c := range []struct {
		name    string
		size    int64
		measure func(ctx context.Context, path string) (string, int64, error)
		want    error
	}{
		{"a failed read", int64(len(body)), failingRead, ErrFetch},
		{"another size", int64(len(body)) + 7, nil, ErrDigest},
	} {
		s.measure = c.measure
		if _, err := ensure(s, sum(body), c.size, address, time.Minute); !errors.Is(err, c.want) || errors.Is(err, ErrDeadline) {
			t.Fatalf("%s gave %v", c.name, err)
		}
		data, err := os.ReadFile(s.Path(sum(body)))
		if err != nil || sum(data) != sum(body) || fetches.Load() != 1 {
			t.Fatalf("%s removed or replaced the held image: %v, %d fetches", c.name, err, fetches.Load())
		}
	}
	if s.Tracked() != 0 || s.Reserved() != 0 {
		t.Fatalf("%d digests tracked, %d bytes reserved", s.Tracked(), s.Reserved())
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
		if _, err := ensure(s, sum(body), int64(len(body)), address, time.Minute); !errors.Is(err, c.want) {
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
	if err := s.Delete(context.Background(), "a"); err == nil || errors.Is(err, ErrNotFound) {
		t.Fatalf("%v", err)
	}
	// without a Free of its own the store reads the volume: a fetch is admitted, or refused for want of room
	body := []byte("the image")
	volume, _ := store(t, body, 0)
	volume.Free = nil
	if _, err := ensure(volume, sum(body), int64(len(body)), address, time.Minute); err != nil && !errors.Is(err, ErrDisk) {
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

// A start holds the image (its create has not read it yet) and a delete comes: the delete waits within its deadline
// and fails ErrInUse, the file stays; once the start let go, a delete removes it.
func TestADeleteOfAnImageAStartUsesWaitsAndNeverRemovesIt(t *testing.T) {
	body := []byte("the image")
	s, _ := store(t, body, 1<<40)
	path, release, err := s.Ensure(context.Background(), sum(body), int64(len(body)), orderReserve, address, time.Minute)
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 150*time.Millisecond)
	defer cancel()
	if err := s.Delete(ctx, sum(body)); !errors.Is(err, ErrInUse) {
		t.Fatalf("a delete of an image in use gave %v", err)
	}
	if _, err := os.Stat(path); err != nil {
		t.Fatal("the image a start uses was removed")
	}
	// a delete whose deadline passed before it got the digest's place fails the same
	_, hold, _ := s.lock(context.Background(), sum(body))
	ended, stop := context.WithCancel(context.Background())
	stop()
	if err := s.Delete(ended, sum(body)); !errors.Is(err, ErrInUse) {
		t.Fatalf("%v", err)
	}
	hold()
	release()
	if err := s.Delete(context.Background(), sum(body)); err != nil {
		t.Fatalf("a delete after the start let go: %v", err)
	}
	if _, err := os.Stat(path); err == nil || s.Tracked() != 0 {
		t.Fatal("the image stayed after its delete, or its state")
	}
}

// A delete whose deadline ended removes nothing, also an image no start holds: one whose context ended before it
// began (lock looks at it before its select), and one whose deadline ends while it waits for the digest's place; each
// fails ErrInUse, the image stays, and nothing of the digest stays taken.
func TestADeleteWhoseDeadlineEndedRemovesNoImage(t *testing.T) {
	body := []byte("the image")
	s, _ := store(t, body, 1<<40)
	path, err := ensure(s, sum(body), int64(len(body)), address, time.Minute)
	if err != nil {
		t.Fatal(err)
	}
	ended, stop := context.WithCancel(context.Background())
	stop()
	if err := s.Delete(ended, sum(body)); !errors.Is(err, ErrInUse) || !errors.Is(err, context.Canceled) {
		t.Fatalf("a delete after its deadline gave %v", err)
	}
	if _, err := os.Stat(path); err != nil || s.Tracked() != 0 {
		t.Fatalf("a delete after its deadline removed the image or kept its state: %v, %d", err, s.Tracked())
	}
	_, hold, _ := s.lock(context.Background(), sum(body))
	waiting, cancel := context.WithTimeout(context.Background(), 100*time.Millisecond)
	defer cancel()
	start := time.Now()
	if err := s.Delete(waiting, sum(body)); !errors.Is(err, ErrInUse) || !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("a delete whose deadline ended while it waited gave %v", err)
	}
	if elapsed := time.Since(start); elapsed > 2*time.Second {
		t.Fatalf("the waiting delete took %v", elapsed)
	}
	hold()
	if _, err := os.Stat(path); err != nil || s.Tracked() != 0 {
		t.Fatalf("a delete whose deadline ended while it waited removed the image or kept its state: %v", err)
	}
	if _, _, err := s.lock(ended, sum(body)); err == nil || s.Tracked() != 0 {
		t.Fatal("an ended context took the place of a free digest")
	}
}

// The other order: a delete waits for a start that holds the image, the start lets go while the delete waits, and the
// delete then removes it; a start that comes while the delete runs waits for it and fetches the image anew.
func TestAStartThatLetsGoWhileADeleteWaitsLetsTheDeleteEnd(t *testing.T) {
	body := []byte("the image")
	s, fetches := store(t, body, 1<<40)
	_, release, err := s.Ensure(context.Background(), sum(body), int64(len(body)), orderReserve, address, time.Minute)
	if err != nil {
		t.Fatal(err)
	}
	deleted := make(chan error, 1)
	go func() { deleted <- s.Delete(context.Background(), sum(body)) }()
	// the delete holds the digest's place and waits for the start
	for s.waiting(sum(body)) {
		time.Sleep(5 * time.Millisecond)
	}
	select {
	case err := <-deleted:
		t.Fatalf("the delete ended while the image was in use: %v", err)
	case <-time.After(100 * time.Millisecond):
	}
	again := make(chan error, 1)
	go func() {
		_, err := ensure(s, sum(body), int64(len(body)), address, time.Minute)
		again <- err
	}()
	release()
	if err := <-deleted; err != nil {
		t.Fatalf("the delete after the start let go: %v", err)
	}
	if err := <-again; err != nil || fetches.Load() != 2 {
		t.Fatalf("the start after the delete: %v, %d fetches", err, fetches.Load())
	}
}

// waiting is whether nobody holds the place of sha yet (tests).
func (s *Store) waiting(sha string) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	state, ok := s.digests[sha]
	return !ok || len(state.place) == 0
}

// Many starts of one digest whose deadlines end while another holds its place, then a reuse: the state of the digest
// goes once nothing holds or waits for it, and a later start finds the place free.
func TestTheStateOfADigestGoesWhenNothingHoldsOrWaitsForIt(t *testing.T) {
	body := []byte("the image")
	s, _ := store(t, body, 1<<40)
	_, hold, _ := s.lock(context.Background(), sum(body))
	var wg sync.WaitGroup
	for i := 0; i < 16; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			ctx, cancel := context.WithCancel(context.Background())
			if i%2 == 0 {
				cancel()
			} else {
				defer cancel()
				go func() {
					time.Sleep(20 * time.Millisecond)
					cancel()
				}()
			}
			if _, _, err := s.lock(ctx, sum(body)); err == nil {
				t.Error("a wait on a held place ended with the place")
			}
		}()
	}
	wg.Wait()
	if s.Tracked() != 1 {
		t.Fatalf("%d digests tracked while one place is held", s.Tracked())
	}
	hold()
	if s.Tracked() != 0 {
		t.Fatalf("%d digests tracked after every wait ended", s.Tracked())
	}
	if _, err := ensure(s, sum(body), int64(len(body)), address, time.Minute); err != nil || s.Tracked() != 0 {
		t.Fatalf("the reuse of the digest: %v, %d tracked", err, s.Tracked())
	}
}

// A check of a held image that ends only because the order's time ran out proves nothing: the file stays; the same for
// the check right after the rename of a fetch.
func TestAnInterruptedHashRemovesNothing(t *testing.T) {
	body := []byte("the image")
	s, fetches := store(t, body, 1<<40)
	if _, err := ensure(s, sum(body), int64(len(body)), address, time.Minute); err != nil {
		t.Fatal(err)
	}
	parent, cancel := context.WithCancel(context.Background())
	defer cancel()
	s.measure = func(ctx context.Context, _ string) (string, int64, error) {
		cancel()
		<-ctx.Done()
		return "", 0, ctx.Err()
	}
	if _, _, err := s.Ensure(parent, sum(body), int64(len(body)), orderReserve, address, time.Minute); !errors.Is(err, ErrFetch) {
		t.Fatalf("an interrupted check gave %v", err)
	}
	if _, err := os.Stat(s.Path(sum(body))); err != nil || fetches.Load() != 1 {
		t.Fatalf("an interrupted check removed or fetched the held image: %v, %d fetches", err, fetches.Load())
	}
	// a fetch whose last check is interrupted keeps the renamed file for the next check
	other, _ := store(t, body, 1<<40)
	checks := 0
	stop, end := context.WithCancel(context.Background())
	defer end()
	other.measure = func(ctx context.Context, path string) (string, int64, error) {
		checks++
		if checks == 1 {
			return digestOf(ctx, path)
		}
		end()
		<-ctx.Done()
		return "", 0, ctx.Err()
	}
	if _, _, err := other.Ensure(stop, sum(body), int64(len(body)), orderReserve, address, time.Minute); !errors.Is(err, ErrFetch) {
		t.Fatalf("%v", err)
	}
	if _, err := os.Stat(other.Path(sum(body))); err != nil {
		t.Fatal("an interrupted check after the rename removed the image")
	}
}

// Two fetches of different images at once on a volume with room for one of them and the orders' reserve: the second
// is refused ErrDisk while the first is in flight, and admitted once it ended.
func TestSimultaneousDownloadsReserveTheirRoom(t *testing.T) {
	first, second := []byte(strings.Repeat("a", 1000)), []byte(strings.Repeat("b", 1000))
	s, _ := store(t, nil, orderReserve+1500)
	started, finish := make(chan struct{}), make(chan struct{})
	s.Fetch = func(_ context.Context, from string, out io.Writer, limit int64, _ time.Duration) (int64, error) {
		body := second
		if limit == int64(len(first)) && from == address+"/first" {
			body = first
			close(started)
			<-finish
		}
		n, err := out.Write(body)
		return int64(n), err
	}
	done := make(chan error, 1)
	go func() {
		_, err := ensure(s, sum(first), int64(len(first)), address+"/first", time.Minute)
		done <- err
	}()
	<-started
	if s.Reserved() != uint64(len(first)) {
		t.Fatalf("%d bytes reserved during the first fetch", s.Reserved())
	}
	if _, err := ensure(s, sum(second), int64(len(second)), address, time.Minute); !errors.Is(err, ErrDisk) {
		t.Fatalf("a second fetch beside the first was admitted: %v", err)
	}
	close(finish)
	if err := <-done; err != nil {
		t.Fatal(err)
	}
	if _, err := ensure(s, sum(second), int64(len(second)), address, time.Minute); err != nil || s.Reserved() != 0 {
		t.Fatalf("the second fetch after the first: %v, %d reserved", err, s.Reserved())
	}
}

// steered is a context a test ends at an exact look: the first alive calls of Err find it alive and every later one
// ended. Its Done never becomes ready and first runs onDone with the number of its call: a select evaluates its
// channels before it picks a case, so onDone runs right before the select that called Done picks one.
type steered struct {
	context.Context
	alive  int
	looks  int
	dones  int
	onDone func(call int)
}

func (c *steered) Err() error {
	c.looks++
	if c.looks > c.alive {
		return context.Canceled
	}
	return nil
}

func (c *steered) Done() <-chan struct{} {
	c.dones++
	if c.onDone != nil {
		c.onDone(c.dones)
	}
	return nil
}

// A delete whose context ends at one of its looks after the admission removes nothing and gives back what it took:
// right after it took the digest's place (lock), at the first look of the wait for the starts (idle) and right before
// the removal (Delete). Each case ends at exactly its look, without a wait and without two ready cases of a select.
func TestADeleteWhoseContextEndsAtEachLookRemovesNoImage(t *testing.T) {
	body := []byte("the image")
	s, _ := store(t, body, 1<<40)
	path, err := ensure(s, sum(body), int64(len(body)), address, time.Minute)
	if err != nil {
		t.Fatal(err)
	}
	for _, c := range []struct {
		name  string
		alive int
	}{
		{"after the place was taken", 1},
		{"at the first look of the wait", 2},
		{"right before the removal", 3},
	} {
		ctx := &steered{Context: context.Background(), alive: c.alive}
		if err := s.Delete(ctx, sum(body)); !errors.Is(err, ErrInUse) || !errors.Is(err, context.Canceled) {
			t.Fatalf("%s: %v", c.name, err)
		}
		if ctx.looks != c.alive+1 {
			t.Fatalf("%s: the delete ended after %d looks, not at look %d", c.name, ctx.looks, c.alive+1)
		}
		if _, err := os.Stat(path); err != nil || s.Tracked() != 0 {
			t.Fatalf("%s: the image was removed or its state kept: %v, %d tracked", c.name, err, s.Tracked())
		}
	}
	// a context alive at every look removes it: two looks of the admission, one of the wait, one before the removal
	live := &steered{Context: context.Background(), alive: 4}
	if err := s.Delete(live, sum(body)); err != nil || live.looks != 4 {
		t.Fatalf("a delete with its context alive: %v after %d looks", err, live.looks)
	}
	if _, err := os.Stat(path); err == nil || s.Tracked() != 0 {
		t.Fatal("the image stayed after its delete, or its state")
	}
}

// A delete waits for a start that holds the image, and the start lets go right before the wait's select picks a case
// (the second Done: the first is the admission's select): the wait wakes by the release, looks again, finds no start
// and the delete removes the image - no deadline, no sleep and no race decide it.
func TestADeleteWakesWhenTheStartItWaitsForLetsGo(t *testing.T) {
	body := []byte("the image")
	s, _ := store(t, body, 1<<40)
	path, release, err := s.Ensure(context.Background(), sum(body), int64(len(body)), orderReserve, address, time.Minute)
	if err != nil {
		t.Fatal(err)
	}
	ctx := &steered{Context: context.Background(), alive: 5, onDone: func(call int) {
		if call == 2 {
			release()
		}
	}}
	if err := s.Delete(ctx, sum(body)); err != nil {
		t.Fatalf("the delete after the start let go: %v", err)
	}
	// two looks of the admission, two of the wait (before and after the release), one before the removal
	if ctx.dones != 2 || ctx.looks != 5 {
		t.Fatalf("%d selects and %d looks: the wait did not wake by the release", ctx.dones, ctx.looks)
	}
	if _, err := os.Stat(path); err == nil || s.Tracked() != 0 {
		t.Fatal("the image stayed after its delete, or its state")
	}
}

// The hash of a file from the disk: a context that ended before a read ends it at once, and a read that fails (a
// directory opens but cannot be read) fails it; neither gives a SHA-256. A readable file gives its SHA-256 and size.
func TestTheHashOfAFileEndsWithItsContextOrAFailedRead(t *testing.T) {
	body := []byte("the image")
	path := filepath.Join(t.TempDir(), "image")
	if err := os.WriteFile(path, body, 0o600); err != nil {
		t.Fatal(err)
	}
	ended, stop := context.WithCancel(context.Background())
	stop()
	if found, total, err := digestOf(ended, path); !errors.Is(err, context.Canceled) || found != "" || total != 0 {
		t.Fatalf("a hash after its context ended: %q, %d, %v", found, total, err)
	}
	if found, total, err := digestOf(context.Background(), t.TempDir()); err == nil || found != "" || total != 0 {
		t.Fatalf("a hash of a directory: %q, %d, %v", found, total, err)
	}
	found, total, err := digestOf(context.Background(), path)
	if err != nil || found != sum(body) || total != int64(len(body)) {
		t.Fatalf("a hash of the image: %q, %d, %v", found, total, err)
	}
}

// cut marks only an error that a deadline cut short as ErrDeadline, keeping its identity: one of a step that ran out of
// its own time while the Ensure's context lives on, and any of a step whose context's deadline passed; an image that
// does not match, a volume without room and an error before any deadline stay what they are.
func TestOnlyADeadlineThatCutAStepShortIsTheFaultDeadline(t *testing.T) {
	expired, cancel := context.WithDeadline(context.Background(), time.Time{})
	defer cancel()
	failed := errors.New("executor: connection reset")
	timedOut := errors.Join(errors.New("executor"), context.DeadlineExceeded)
	for _, c := range []struct {
		name     string
		ctx      context.Context
		err      error
		deadline bool
	}{
		{"an error before any deadline", context.Background(), failed, false},
		{"a step that ran out of its own time", context.Background(), timedOut, true},
		{"a step the deadline cut short", expired, failed, true},
		{"an image that does not match", expired, ErrDigest, false},
		{"no room", expired, ErrDisk, false},
	} {
		got := cut(c.ctx, c.err)
		if !errors.Is(got, c.err) || errors.Is(got, ErrDeadline) != c.deadline || (!c.deadline && got != c.err) {
			t.Fatalf("%s: %v", c.name, got)
		}
	}
}

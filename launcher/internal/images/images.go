// Package images is the launcher's store of images (ADR-2020 section 3 point 1, D-2020-8): one file per SHA-256 in the
// launcher's images directory. The store fetches an image it does not hold from the address its caller names, and
// checks every image by its size and SHA-256 before use, also one it holds already; the fetch has a deadline and a
// bound of its size (L4). No start order of this revision's contract names an address (#2231, ML-05 part 2, adds it
// to the contract and the launcher together), so the launcher names none and a start of an image it does not hold
// fails `image_fetch`; the fetch is the store's part #2231 connects.
//
// One fetch or delete per digest at a time: two starts of one image wait for each other only while the image is
// checked (the wait ends with their deadline), each fetch writes a temporary file of its own, synced to the disk, and
// the file is hashed again from the disk before it takes the image's name, so no other fetch, no torn write and no
// change on the disk can pass as the image. A checked image stays in use until the start's limactl create has read it
// (Ensure's release): a delete of it, and a start whose check of it failed and that would remove or replace it, wait for
// every such use within their deadline and never remove a file a start is using, while starts of one image hold it side
// by side. An Ensure its deadline cut short is ErrDeadline (the fault deadline). A check whose read failed, for any
// reason, proves nothing and removes nothing, and a fetch is admitted only with room for itself, every fetch in
// flight and the reserve its start order names (reserve_gib, the hub's value; the store has none of its own).
package images

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"

	"github.com/DFXswiss/agent/launcher/internal/host"
)

var (
	// ErrFetch is an image that could not be fetched, also one whose order names no address (the fault image_fetch).
	ErrFetch = errors.New("images: fetch")
	// ErrDigest is an image whose bytes do not have its SHA-256 or its size (the fault image_digest).
	ErrDigest = errors.New("images: digest")
	// ErrDisk is no room for the image on the volume (the fault disk).
	ErrDisk = errors.New("images: disk")
	// ErrNotFound is a delete of an image the launcher does not hold (the fault not_found).
	ErrNotFound = errors.New("images: not found")
	// ErrInUse is a delete whose deadline passed before it removed the image - while a start still used it, while it
	// waited for the digest's place, or before it began (the fault deadline).
	ErrInUse = errors.New("images: in use")
	// ErrDeadline is an Ensure that its own deadline (its timeout, or the caller's) cut short, also while the order's
	// context lives on (the fault deadline, L4); it wraps the error of the step it cut short.
	ErrDeadline = errors.New("images: deadline")
)

const partial = ".partial-"

// Fetcher writes the bytes at an image address to out (hub.Client.Fetch).
type Fetcher func(ctx context.Context, address string, out io.Writer, limit int64, timeout time.Duration) (int64, error)

// Store is the images directory.
type Store struct {
	Dir   string
	Fetch Fetcher
	// Free is the free space of the volume (host.Volume; tests replace it).
	Free func(path string) (uint64, error)

	// rename, syncFile and measure are os.Rename, (*os.File).Sync and digestOf; the tests replace them to reach their
	// failures.
	rename   func(from, to string) error
	syncFile func(*os.File) error
	measure  func(ctx context.Context, path string) (string, int64, error)

	mu       sync.Mutex
	digests  map[string]*digest
	reserved uint64
}

// digest is the state of one SHA-256 while anything holds or waits for it; it is dropped when nothing does.
type digest struct {
	// place is the one Ensure or Delete of the digest at a time.
	place chan struct{}
	// owners holds or waits for place; users are starts that hold the checked file until their create read it.
	owners int
	users  int
	// freed is closed and replaced whenever a user lets go.
	freed chan struct{}
}

func (s *Store) renameFile(from, to string) error {
	if s.rename != nil {
		return s.rename(from, to)
	}
	return os.Rename(from, to)
}

func (s *Store) sync(file *os.File) error {
	if s.syncFile != nil {
		return s.syncFile(file)
	}
	return file.Sync()
}

// digestOf is the SHA-256 and the size of the file at path, read from the disk.
func (s *Store) digestOf(ctx context.Context, path string) (string, int64, error) {
	if s.measure != nil {
		return s.measure(ctx, path)
	}
	return digestOf(ctx, path)
}

// matches is whether the file at path has the size and SHA-256 of the image.
func (s *Store) matches(ctx context.Context, path, sha string, size int64) (bool, error) {
	found, length, err := s.digestOf(ctx, path)
	if err != nil {
		return false, err
	}
	return found == sha && length == size, nil
}

// Path is the file of an image.
func (s *Store) Path(sha string) string { return filepath.Join(s.Dir, sha) }

func freeSpace(path string) (uint64, error) {
	_, free, err := host.Volume(path)
	return free, err
}

// Clean removes the partial downloads an ended process left behind.
func (s *Store) Clean() {
	entries, _ := os.ReadDir(s.Dir)
	for _, entry := range entries {
		if strings.HasPrefix(entry.Name(), partial) {
			_ = os.Remove(filepath.Join(s.Dir, entry.Name()))
		}
	}
}

// Tracked is the number of digests the store keeps a state of (tests: none once nothing holds or waits).
func (s *Store) Tracked() int {
	s.mu.Lock()
	defer s.mu.Unlock()
	return len(s.digests)
}

// enter is the state of sha, made when missing, counted as held or waited for; the caller holds s.mu.
func (s *Store) enter(sha string) *digest {
	if s.digests == nil {
		s.digests = map[string]*digest{}
	}
	state, ok := s.digests[sha]
	if !ok {
		state = &digest{place: make(chan struct{}, 1), freed: make(chan struct{})}
		s.digests[sha] = state
	}
	state.owners++
	return state
}

// drop forgets the state of sha once nothing holds or waits for it; the caller holds s.mu. A state is in s.digests
// exactly while anything holds or waits for it: enter puts it there with its first count, use counts only a state
// whose place its caller holds, and only drop takes it out, at no count - so a state that comes to no count is the one
// of sha.
func (s *Store) drop(sha string, state *digest) {
	if state.owners == 0 && state.users == 0 {
		delete(s.digests, sha)
	}
}

// lock takes the one place of a digest, waiting at most until ctx ends; its state stays while the place is held. A ctx
// that ended already is refused before the admission, and a place taken while ctx ended (a select picks either of two
// ready cases) is given back at once: no step runs on a place its deadline does not cover.
func (s *Store) lock(ctx context.Context, sha string) (*digest, func(), error) {
	if err := ctx.Err(); err != nil {
		return nil, nil, err
	}
	s.mu.Lock()
	state := s.enter(sha)
	s.mu.Unlock()
	leave := func() {
		s.mu.Lock()
		state.owners--
		s.drop(sha, state)
		s.mu.Unlock()
	}
	select {
	case state.place <- struct{}{}:
		unlock := func() {
			<-state.place
			leave()
		}
		if err := ctx.Err(); err != nil {
			unlock()
			return nil, nil, err
		}
		return state, unlock, nil
	case <-ctx.Done():
		leave()
		return nil, nil, ctx.Err()
	}
}

// use marks the checked image of sha in use by one start; its release, once, lets it go.
func (s *Store) use(sha string, state *digest) func() {
	s.mu.Lock()
	state.users++
	s.mu.Unlock()
	var once sync.Once
	return func() {
		once.Do(func() {
			s.mu.Lock()
			state.users--
			close(state.freed)
			state.freed = make(chan struct{})
			s.drop(sha, state)
			s.mu.Unlock()
		})
	}
}

// idle waits until no start holds the checked image of the digest whose place the caller holds (Delete, and Ensure
// before it removes or replaces the file), at most until ctx ends (its error, also when it ended before the first look).
func (s *Store) idle(ctx context.Context, state *digest) error {
	for {
		if err := ctx.Err(); err != nil {
			return err
		}
		s.mu.Lock()
		users, freed := state.users, state.freed
		s.mu.Unlock()
		if users == 0 {
			return nil
		}
		select {
		case <-freed:
		case <-ctx.Done():
			return ctx.Err()
		}
	}
}

// digestOf hashes a file from the disk.
func digestOf(ctx context.Context, path string) (string, int64, error) {
	file, err := os.Open(path)
	if err != nil {
		return "", 0, err
	}
	defer file.Close()
	hash := sha256.New()
	buffer := make([]byte, 1<<20)
	var total int64
	for {
		if err := ctx.Err(); err != nil {
			return "", total, err
		}
		n, err := file.Read(buffer)
		hash.Write(buffer[:n])
		total += int64(n)
		if err == io.EOF {
			return hex.EncodeToString(hash.Sum(nil)), total, nil
		}
		if err != nil {
			return "", total, err
		}
	}
}

// cut marks err of an Ensure that its deadline cut short as ErrDeadline, keeping err's identity (errors.Is finds both);
// a digest that does not match and a volume without room stay what they are.
func cut(ctx context.Context, err error) error {
	expired := errors.Is(ctx.Err(), context.DeadlineExceeded) || errors.Is(err, context.DeadlineExceeded)
	if !expired || errors.Is(err, ErrDigest) || errors.Is(err, ErrDisk) {
		return err
	}
	return fmt.Errorf("%w: %w", ErrDeadline, err)
}

// Ensure makes the image of sha (size bytes) present and checked, fetching it from address within timeout when it is
// missing and the volume keeps keep bytes free after it (the reserve of the start order), and returns its path with its
// release: the image stays in use until release is called (after limactl create read it), and a delete waits until
// then. A held file is never removed by Ensure: one that cannot be read (also a read that ran out of time) stays and the
// start fails ErrFetch; one with the order's SHA-256 and another size stays and the start fails ErrDigest (the order is
// inconsistent); one whose bytes are not the image's is replaced only by a fetch whose checked bytes are renamed over
// it, once no start holds it (as Delete waits). An Ensure its deadline cut short is ErrDeadline.
func (s *Store) Ensure(ctx context.Context, sha string, size int64, keep uint64, address string, timeout time.Duration) (string, func(), error) {
	ctx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	path, release, err := s.ensure(ctx, sha, size, keep, address)
	if err != nil {
		return "", nil, cut(ctx, err)
	}
	return path, release, nil
}

func (s *Store) ensure(ctx context.Context, sha string, size int64, keep uint64, address string) (string, func(), error) {
	state, release, err := s.lock(ctx, sha)
	if err != nil {
		return "", nil, fmt.Errorf("%w: %w", ErrFetch, err)
	}
	defer release()
	path := s.Path(sha)
	if info, err := os.Lstat(path); err == nil && info.Mode().IsRegular() {
		found, length, err := s.digestOf(ctx, path)
		switch {
		case err != nil:
			// a read that failed or ran out of time proves nothing about the file: it stays as it is
			return "", nil, fmt.Errorf("%w: the check of the held image ended: %w", ErrFetch, err)
		case found == sha && length == size:
			return path, s.use(sha, state), nil
		case found == sha:
			// the bytes have the order's SHA-256 and another size: the order is inconsistent, not the file
			return "", nil, fmt.Errorf("%w: the held image has the order's SHA-256 and %d bytes, the order names %d",
				ErrDigest, length, size)
		}
	}
	// a held file whose bytes are not the image's is replaced only by a fetch whose bytes were checked, renamed over it
	// (fetch), and never while a start holds it for its create
	if err := s.idle(ctx, state); err != nil {
		return "", nil, fmt.Errorf("%w: a start holds the image: %w", ErrFetch, err)
	}
	if address == "" {
		return "", nil, fmt.Errorf("%w: the order names no address of an image the launcher does not hold", ErrFetch)
	}
	unreserve, err := s.reserve(size, keep)
	if err != nil {
		return "", nil, err
	}
	defer unreserve()
	if err := s.fetch(ctx, sha, size, address, path); err != nil {
		return "", nil, err
	}
	return path, s.use(sha, state), nil
}

// reserve admits a fetch of size bytes when the volume has room for it, for every fetch in flight and for keep, the
// reserve the start order names; the room stays reserved until the fetch ended.
func (s *Store) reserve(size int64, keep uint64) (func(), error) {
	free := s.Free
	if free == nil {
		free = freeSpace
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	room, err := free(s.Dir)
	if err != nil || room < s.reserved+uint64(size)+keep {
		return nil, ErrDisk
	}
	s.reserved += uint64(size)
	return func() {
		s.mu.Lock()
		s.reserved -= uint64(size)
		s.mu.Unlock()
	}, nil
}

// Reserved is the room the fetches in flight hold (tests).
func (s *Store) Reserved() uint64 {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.reserved
}

func (s *Store) fetch(ctx context.Context, sha string, size int64, address, path string) error {
	file, err := os.CreateTemp(s.Dir, partial+sha+"-*")
	if err != nil {
		return fmt.Errorf("%w: %w", ErrFetch, err)
	}
	temp := file.Name()
	defer os.Remove(temp)
	deadline, _ := ctx.Deadline()
	written, err := s.Fetch(ctx, address, file, size, time.Until(deadline))
	syncErr := s.sync(file)
	closeErr := file.Close()
	if err != nil || syncErr != nil || closeErr != nil {
		return fmt.Errorf("%w: %w", ErrFetch, errors.Join(err, syncErr, closeErr))
	}
	if written != size {
		return ErrDigest
	}
	// the bytes on the disk, not the stream, decide
	ok, err := s.matches(ctx, temp, sha, size)
	if err != nil {
		return fmt.Errorf("%w: %w", ErrFetch, err)
	}
	if !ok {
		return ErrDigest
	}
	if err := s.renameFile(temp, path); err != nil {
		return fmt.Errorf("%w: %w", ErrFetch, err)
	}
	syncDir(s.Dir)
	// and the file under its name once more, right before it is used; a read that failed or ran out of time proves
	// nothing and keeps the file
	ok, err = s.matches(ctx, path, sha, size)
	if err != nil {
		return fmt.Errorf("%w: the check of the fetched image ended: %w", ErrFetch, err)
	}
	if !ok {
		_ = os.Remove(path)
		return ErrDigest
	}
	return nil
}

// syncDir syncs the directory's entries to the disk, so the new name of an image survives a power loss; a directory
// that cannot be opened is left as it is (the image is checked again before every use).
func syncDir(dir string) {
	if handle, err := os.Open(dir); err == nil {
		_ = handle.Sync()
		_ = handle.Close()
	}
}

// Delete removes the image of sha once no start uses it: it takes the digest's place (no check or fetch of it runs
// meanwhile) and waits until every start that holds the image let it go, at most until ctx ends (ErrInUse). A ctx that
// ended - before the admission, while it waited or right before the removal - removes nothing, also an image no start
// holds, and gives back what it took.
func (s *Store) Delete(ctx context.Context, sha string) error {
	state, release, err := s.lock(ctx, sha)
	if err != nil {
		return fmt.Errorf("%w: %w", ErrInUse, err)
	}
	defer release()
	if err := s.idle(ctx, state); err != nil {
		return fmt.Errorf("%w: %w", ErrInUse, err)
	}
	if err := ctx.Err(); err != nil {
		return fmt.Errorf("%w: %w", ErrInUse, err)
	}
	err = os.Remove(s.Path(sha))
	if errors.Is(err, os.ErrNotExist) {
		return ErrNotFound
	}
	return err
}

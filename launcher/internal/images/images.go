// Package images is the launcher's store of images (ADR-2020 section 3 point 1, D-2020-8): one file per SHA-256 in the
// launcher's images directory. At a start the launcher fetches the image from the address of the signed order when it
// does not hold it, and checks every image by its size and SHA-256 before use, also one it holds already; the fetch
// has a deadline and a bound of its size (L4).
//
// One fetch per digest at a time: two starts of one image wait for each other (the wait ends with their deadline),
// each fetch writes a temporary file of its own, synced to the disk, and the file is hashed again from the disk before
// it takes the image's name, so no other fetch, no torn write and no change on the disk can pass as the image.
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
)

const (
	// Reserve is the room that stays free on the volume after a fetch, for the disks of the running VMs.
	Reserve = 8 << 30
	partial = ".partial-"
)

// Fetcher writes the bytes at an image address to out (hub.Client.Fetch).
type Fetcher func(ctx context.Context, address string, out io.Writer, limit int64, timeout time.Duration) (int64, error)

// Store is the images directory.
type Store struct {
	Dir   string
	Fetch Fetcher
	// Free is the free space of the volume (host.Volume; tests replace it).
	Free func(path string) (uint64, error)

	// rename and syncFile are os.Rename and (*os.File).Sync; the tests replace them to reach their failures.
	rename   func(from, to string) error
	syncFile func(*os.File) error

	mu    sync.Mutex
	locks map[string]chan struct{}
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

// lock takes the one place of a digest, waiting at most until ctx ends.
func (s *Store) lock(ctx context.Context, sha string) (func(), error) {
	s.mu.Lock()
	if s.locks == nil {
		s.locks = map[string]chan struct{}{}
	}
	place, ok := s.locks[sha]
	if !ok {
		place = make(chan struct{}, 1)
		s.locks[sha] = place
	}
	s.mu.Unlock()
	select {
	case place <- struct{}{}:
		return func() { <-place }, nil
	case <-ctx.Done():
		return nil, ctx.Err()
	}
}

// digest hashes a file from the disk.
func digest(ctx context.Context, path string) (string, int64, error) {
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

// matches is whether the file at path has the size and SHA-256 of the image.
func matches(ctx context.Context, path, sha string, size int64) (bool, error) {
	found, length, err := digest(ctx, path)
	if err != nil {
		return false, err
	}
	return found == sha && length == size, nil
}

// Ensure makes the image of sha (size bytes) present and checked, fetching it from address within timeout when it is
// missing, and returns its path. A held file whose bytes do not match is removed and fetched again.
func (s *Store) Ensure(ctx context.Context, sha string, size int64, address string, timeout time.Duration) (string, error) {
	ctx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	release, err := s.lock(ctx, sha)
	if err != nil {
		return "", fmt.Errorf("%w: %v", ErrFetch, err)
	}
	defer release()
	path := s.Path(sha)
	if info, err := os.Lstat(path); err == nil && info.Mode().IsRegular() {
		// a held file that cannot be read or does not match is fetched anew
		if ok, err := matches(ctx, path, sha, size); err == nil && ok {
			return path, nil
		}
		_ = os.Remove(path)
	}
	if address == "" {
		return "", fmt.Errorf("%w: the order names no address of an image the launcher does not hold", ErrFetch)
	}
	free := s.Free
	if free == nil {
		free = freeSpace
	}
	room, err := free(s.Dir)
	if err != nil || room < uint64(size)+Reserve {
		return "", ErrDisk
	}
	if err := s.fetch(ctx, sha, size, address, path); err != nil {
		return "", err
	}
	return path, nil
}

func (s *Store) fetch(ctx context.Context, sha string, size int64, address, path string) error {
	file, err := os.CreateTemp(s.Dir, partial+sha+"-*")
	if err != nil {
		return fmt.Errorf("%w: %v", ErrFetch, err)
	}
	temp := file.Name()
	defer os.Remove(temp)
	deadline, _ := ctx.Deadline()
	written, err := s.Fetch(ctx, address, file, size, time.Until(deadline))
	syncErr := s.sync(file)
	closeErr := file.Close()
	if err != nil || syncErr != nil || closeErr != nil {
		return fmt.Errorf("%w: %v", ErrFetch, errors.Join(err, syncErr, closeErr))
	}
	if written != size {
		return ErrDigest
	}
	// the bytes on the disk, not the stream, decide
	ok, err := matches(ctx, temp, sha, size)
	if err != nil {
		return fmt.Errorf("%w: %v", ErrFetch, err)
	}
	if !ok {
		return ErrDigest
	}
	if err := s.renameFile(temp, path); err != nil {
		return fmt.Errorf("%w: %v", ErrFetch, err)
	}
	syncDir(s.Dir)
	// and the file under its name once more, right before it is used
	if ok, err := matches(ctx, path, sha, size); err != nil || !ok {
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

// Delete removes the image of sha.
func (s *Store) Delete(sha string) error {
	err := os.Remove(s.Path(sha))
	if errors.Is(err, os.ErrNotExist) {
		return ErrNotFound
	}
	return err
}

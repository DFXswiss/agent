// Package images is the launcher's store of images (ADR-2020 section 3 point 1, D-2020-8): one file per SHA-256 in the
// launcher's images directory. At a start the launcher fetches the image when it does not hold it and checks it by
// its SHA-256 before use, also an image it holds already; the fetch has a deadline and a bound of its size (L4).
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
	"time"

	"github.com/DFXswiss/agent/launcher/internal/host"
)

var (
	// ErrFetch is an image that could not be fetched (the fault image_fetch).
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

// Downloader writes the bytes of the image of a digest to out (the hub's image route, package hub).
type Downloader func(ctx context.Context, sha256 string, out io.Writer, limit int64, timeout time.Duration) (int64, error)

// Store is the images directory.
type Store struct {
	Dir      string
	Download Downloader
	// Free is the free space of the volume (host.Volume; tests replace it).
	Free func(path string) (uint64, error)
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

func digest(path string, ctx context.Context) (string, int64, error) {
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

// Ensure makes the image of sha (size bytes) present and checked, fetching it within timeout when it is missing,
// and returns its path. A held file whose bytes do not match is removed and fetched again.
func (s *Store) Ensure(ctx context.Context, sha string, size int64, timeout time.Duration) (string, error) {
	ctx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	path := s.Path(sha)
	if info, err := os.Lstat(path); err == nil && info.Mode().IsRegular() {
		found, length, err := digest(path, ctx)
		if err != nil {
			return "", fmt.Errorf("%w: %v", ErrFetch, err)
		}
		if found == sha && length == size {
			return path, nil
		}
		_ = os.Remove(path)
	}
	free := s.Free
	if free == nil {
		free = freeSpace
	}
	room, err := free(s.Dir)
	if err != nil || room < uint64(size)+Reserve {
		return "", ErrDisk
	}
	temp := filepath.Join(s.Dir, partial+sha)
	file, err := os.OpenFile(temp, os.O_WRONLY|os.O_CREATE|os.O_TRUNC, 0o600)
	if err != nil {
		return "", fmt.Errorf("%w: %v", ErrFetch, err)
	}
	defer os.Remove(temp)
	hash := sha256.New()
	deadline, _ := ctx.Deadline()
	written, err := s.Download(ctx, sha, io.MultiWriter(file, hash), size, time.Until(deadline))
	closeErr := file.Close()
	if err != nil || closeErr != nil {
		return "", fmt.Errorf("%w: %v", ErrFetch, errors.Join(err, closeErr))
	}
	if written != size || hex.EncodeToString(hash.Sum(nil)) != sha {
		return "", ErrDigest
	}
	if err := os.Rename(temp, path); err != nil {
		return "", fmt.Errorf("%w: %v", ErrFetch, err)
	}
	return path, nil
}

// Delete removes the image of sha.
func (s *Store) Delete(sha string) error {
	err := os.Remove(s.Path(sha))
	if errors.Is(err, os.ErrNotExist) {
		return ErrNotFound
	}
	return err
}

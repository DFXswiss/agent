// Package whole writes the launcher's small files of its own whole or not at all (L5): the order ID beside an
// instance, the markers of a start and a delete, the template of a create and the record of a running limactl call.
//
// Write puts the data into a temporary file beside the target, syncs and closes it and renames it over the target, so
// a crash or a failed step at any point leaves either the previous complete file or the new complete one, never a
// truncated one; a failed write removes its temporary file and keeps the previous file. A launcher that ended during a
// write leaves at most its temporary file, which Clean removes at the next start.
//
// Read reads such a small file - and a file Lima keeps beside an instance (its pid file, its lima.yaml) - whole within
// an explicit bound of its kind, and only a regular file: never through a link, never a special file, never more bytes
// than the bound allows (L3), so a damaged file cannot hold or swell the launcher. It tells an invalid file (ErrInvalid)
// from a missing one (fs.ErrNotExist) and from a failed inspection (any other error).
package whole

import (
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"syscall"
)

// TempPrefix begins the name of every temporary file of a write; no other file of the launcher begins with it.
const TempPrefix = ".whole-"

// rename is os.Rename; the tests replace it to reach a replacement that failed at its last step.
var rename = os.Rename

// syncFile is (*os.File).Sync; the tests replace it to reach a replacement whose data did not reach the disk.
var syncFile = (*os.File).Sync

// stat is (*os.File).Stat; the tests replace it to reach a failed inspection and a file that changed after it.
var stat = (*os.File).Stat

// Write replaces the file at path with data (mode 0600) through a temporary file beside it; on any failure the
// temporary file goes and the file at path stays as it was.
func Write(path string, data []byte) error {
	file, err := os.CreateTemp(filepath.Dir(path), TempPrefix+filepath.Base(path)+"-*")
	if err != nil {
		return err
	}
	temp := file.Name()
	_, writeErr := file.Write(data)
	syncErr := syncFile(file)
	closeErr := file.Close()
	if err := errors.Join(writeErr, syncErr, closeErr); err != nil {
		_ = os.Remove(temp)
		return err
	}
	if err := rename(temp, path); err != nil {
		_ = os.Remove(temp)
		return err
	}
	return nil
}

// ErrInvalid is a file that is no regular file of at most its bound: a link, a special file (a directory, a FIFO, a
// device) or a file larger than the bound.
var ErrInvalid = errors.New("whole: no regular file within its bound")

// Open opens the file at path read-only without following a link at its last component and without blocking (a FIFO
// or a device cannot hold the caller) and gives its information read from the opened descriptor (fstat); a link is
// ErrInvalid. The caller checks the kind - nothing of a file that is no regular one is read - and closes the file. Read
// and the reader of the installation's and the identity's files (config.read) open with it.
func Open(path string) (*os.File, os.FileInfo, error) {
	fd, err := syscall.Open(path, syscall.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0)
	if errors.Is(err, syscall.ELOOP) {
		return nil, nil, fmt.Errorf("%w: %s is a link", ErrInvalid, path)
	}
	if err != nil {
		return nil, nil, &os.PathError{Op: "open", Path: path, Err: err}
	}
	file := os.NewFile(uintptr(fd), path)
	info, err := stat(file)
	if err != nil {
		_ = file.Close()
		return nil, nil, err
	}
	return file, info, nil
}

// Read returns the content of the regular file at path, at most limit bytes. The file is opened by Open, checked on the
// opened descriptor and read no further than limit+1 bytes; a link, a special file or a file beyond limit is
// ErrInvalid.
func Read(path string, limit int64) ([]byte, error) {
	file, info, err := Open(path)
	if err != nil {
		return nil, err
	}
	defer file.Close()
	if !info.Mode().IsRegular() || info.Size() > limit {
		return nil, fmt.Errorf("%w: %s (%s, %d bytes)", ErrInvalid, path, info.Mode().Type(), info.Size())
	}
	data, err := io.ReadAll(io.LimitReader(file, limit+1))
	if err != nil {
		return nil, err
	}
	if int64(len(data)) > limit {
		return nil, fmt.Errorf("%w: %s grew beyond %d bytes", ErrInvalid, path, limit)
	}
	return data, nil
}

// Clean removes the temporary files of writes a launcher that ended left in dir and returns how many; a missing or
// unreadable directory holds none.
func Clean(dir string) int {
	entries, _ := os.ReadDir(dir)
	removed := 0
	for _, entry := range entries {
		if strings.HasPrefix(entry.Name(), TempPrefix) && os.Remove(filepath.Join(dir, entry.Name())) == nil {
			removed++
		}
	}
	return removed
}

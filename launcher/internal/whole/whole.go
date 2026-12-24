// Package whole writes the launcher's small files of its own whole or not at all (L5): the order ID beside an
// instance, the markers of a start and a delete, the template of a create and the record of a running limactl call.
//
// Write puts the data into a temporary file beside the target, syncs and closes it and renames it over the target, so
// a crash or a failed step at any point leaves either the previous complete file or the new complete one, never a
// truncated one; a failed write removes its temporary file and keeps the previous file. A launcher that ended during a
// write leaves at most its temporary file, which Clean removes at the next start.
package whole

import (
	"errors"
	"os"
	"path/filepath"
	"strings"
)

// TempPrefix begins the name of every temporary file of a write; no other file of the launcher begins with it.
const TempPrefix = ".whole-"

// rename is os.Rename; the tests replace it to reach a replacement that failed at its last step.
var rename = os.Rename

// Write replaces the file at path with data (mode 0600) through a temporary file beside it; on any failure the
// temporary file goes and the file at path stays as it was.
func Write(path string, data []byte) error {
	file, err := os.CreateTemp(filepath.Dir(path), TempPrefix+filepath.Base(path)+"-*")
	if err != nil {
		return err
	}
	temp := file.Name()
	_, writeErr := file.Write(data)
	syncErr := file.Sync()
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

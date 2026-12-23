// Package logs is the launcher's one log (ADR-2020 L9): a file of fixed size, overwritten in a ring. No log of a VM
// passes through it, and a repeated failure cannot grow it.
//
// Layout: a header of HeaderSize bytes (`agent-launcher-ring/v1 <16 hex: next write offset> <16 hex: data size>`,
// padded with spaces and ended by a line feed), then the data area. Each record is one line; a record that reaches
// the end of the area continues at its start. Reading starts after the write offset and drops the partial first line.
package logs

import (
	"bytes"
	"errors"
	"fmt"
	"os"
	"strconv"
	"sync"
	"syscall"
)

const (
	// HeaderSize is the size of the header.
	HeaderSize = 64
	// Size is the data area of the launcher's log.
	Size = 8 << 20
	// MaxRecord is the longest record; a longer one is cut and marked.
	MaxRecord = 64 << 10
	magic     = "agent-launcher-ring/v1"
)

// Ring is the open log.
type Ring struct {
	mu     sync.Mutex
	file   *os.File
	size   int64
	offset int64
}

// Open opens the ring at path with a data area of size bytes, creating it (0600, never following a symbolic link)
// when it is missing or its header does not fit; an existing ring keeps its records.
func Open(path string, size int64) (*Ring, error) {
	if size < 1024 {
		return nil, errors.New("logs: ring smaller than 1 KiB")
	}
	fd, err := syscall.Open(path, syscall.O_RDWR|syscall.O_CREAT|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0o600)
	if err != nil {
		return nil, fmt.Errorf("logs: open %s: %w", path, err)
	}
	file := os.NewFile(uintptr(fd), path)
	ring := &Ring{file: file, size: size}
	header := make([]byte, HeaderSize)
	_, readErr := file.ReadAt(header, 0)
	offset, valid := parseHeader(header, size)
	info, err := file.Stat()
	if err == nil && (readErr != nil || !valid || info.Size() != HeaderSize+size) {
		// a ring of another size or with a broken header starts empty: none of its old bytes passes as a record
		err = file.Truncate(0)
		if err == nil {
			err = file.Truncate(HeaderSize + size)
		}
		offset = 0
	}
	ring.offset = offset
	if err == nil {
		err = ring.writeHeader()
	}
	if err != nil {
		file.Close()
		return nil, fmt.Errorf("logs: prepare %s: %w", path, err)
	}
	return ring, nil
}

func parseHeader(header []byte, size int64) (int64, bool) {
	fields := bytes.Fields(header)
	if len(fields) != 3 || string(fields[0]) != magic || len(fields[1]) != 16 || len(fields[2]) != 16 {
		return 0, false
	}
	offset, errOffset := strconv.ParseInt(string(fields[1]), 16, 64)
	stored, errSize := strconv.ParseInt(string(fields[2]), 16, 64)
	if errOffset != nil || errSize != nil || stored != size || offset < 0 || offset >= size {
		return 0, false
	}
	return offset, true
}

func (r *Ring) writeHeader() error {
	header := fmt.Sprintf("%s %016x %016x", magic, r.offset, r.size)
	line := make([]byte, HeaderSize)
	for i := range line {
		line[i] = ' '
	}
	copy(line, header)
	line[HeaderSize-1] = '\n'
	_, err := r.file.WriteAt(line, 0)
	return err
}

// Write appends one record (a line feed inside it becomes a space).
func (r *Ring) Write(record []byte) error {
	line := bytes.ReplaceAll(record, []byte{'\n'}, []byte{' '})
	if len(line) > MaxRecord {
		line = append(line[:MaxRecord-len(" [cut]")], " [cut]"...)
	}
	line = append(line, '\n')
	r.mu.Lock()
	defer r.mu.Unlock()
	for len(line) > 0 {
		room := r.size - r.offset
		part := line
		if int64(len(part)) > room {
			part = part[:room]
		}
		if _, err := r.file.WriteAt(part, HeaderSize+r.offset); err != nil {
			return err
		}
		r.offset = (r.offset + int64(len(part))) % r.size
		line = line[len(part):]
	}
	return r.writeHeader()
}

// Sync flushes the ring to the disk (after an evidence snapshot).
func (r *Ring) Sync() error {
	r.mu.Lock()
	defer r.mu.Unlock()
	return r.file.Sync()
}

// Records are the complete records of the ring, oldest first.
func (r *Ring) Records() ([][]byte, error) {
	r.mu.Lock()
	data := make([]byte, r.size)
	_, err := r.file.ReadAt(data, HeaderSize)
	offset := r.offset
	r.mu.Unlock()
	if err != nil {
		return nil, err
	}
	// a ring that never wrapped holds zeros after the write offset; once it wrapped, the bytes after the offset begin
	// with the tail of a partly overwritten record, which is dropped
	wrapped := data[offset] != 0
	ordered := data[:offset]
	if wrapped {
		ordered = append(append([]byte{}, data[offset:]...), data[:offset]...)
	}
	lines := bytes.Split(ordered, []byte{'\n'})
	var records [][]byte
	for index, line := range lines[:len(lines)-1] {
		if index == 0 && wrapped {
			continue
		}
		if len(line) > 0 {
			records = append(records, line)
		}
	}
	return records, nil
}

// Close closes the file.
func (r *Ring) Close() error { return r.file.Close() }

// FileSize is the size of the file on disk (header and data area).
func (r *Ring) FileSize() (int64, error) {
	info, err := r.file.Stat()
	if err != nil {
		return 0, err
	}
	return info.Size(), nil
}

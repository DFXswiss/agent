package logs

// L9 (ADR-2020 section 6): one log file of fixed size, overwritten in a ring.

import (
	"bytes"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
)

func TestTheRingKeepsItsSizeAndTheNewestRecords(t *testing.T) {
	path := filepath.Join(t.TempDir(), "launcher.log")
	ring, err := Open(path, 4096)
	if err != nil {
		t.Fatal(err)
	}
	for i := 0; i < 1000; i++ {
		if err := ring.Write([]byte(fmt.Sprintf("record %04d %s", i, strings.Repeat("x", i%37)))); err != nil {
			t.Fatal(err)
		}
	}
	size, _ := ring.FileSize()
	if size != HeaderSize+4096 {
		t.Fatalf("the file grew to %d bytes", size)
	}
	records, err := ring.Records()
	if err != nil {
		t.Fatal(err)
	}
	if len(records) < 50 || !bytes.HasPrefix(records[len(records)-1], []byte("record 0999 ")) {
		t.Fatalf("newest record %q of %d", records[len(records)-1], len(records))
	}
	for index, record := range records {
		if !bytes.HasPrefix(record, []byte("record ")) {
			t.Fatalf("record %d is partial: %q", index, record)
		}
		if index > 0 && string(record[:11]) <= string(records[index-1][:11]) {
			t.Fatalf("records out of order at %d", index)
		}
	}
	if bytes.HasPrefix(records[0], []byte("record 0000 ")) {
		t.Fatal("the oldest record was not overwritten")
	}
}

func TestTheRingSurvivesAReopenAndARecordAcrossItsEnd(t *testing.T) {
	path := filepath.Join(t.TempDir(), "launcher.log")
	ring, _ := Open(path, 1024)
	for i := 0; i < 40; i++ {
		ring.Write([]byte(fmt.Sprintf("first %02d %s", i, strings.Repeat("y", 50))))
	}
	ring.Close()
	again, err := Open(path, 1024)
	if err != nil {
		t.Fatal(err)
	}
	again.Write([]byte("after the reopen"))
	records, _ := again.Records()
	if string(records[len(records)-1]) != "after the reopen" {
		t.Fatalf("newest %q", records[len(records)-1])
	}
	if !bytes.HasPrefix(records[len(records)-2], []byte("first 39 ")) {
		t.Fatalf("the records before the reopen are gone: %q", records[len(records)-2])
	}
}

func TestALongRecordIsCutAndALineFeedCannotSplitIt(t *testing.T) {
	ring, _ := Open(filepath.Join(t.TempDir(), "launcher.log"), MaxRecord*2)
	ring.Write(bytes.Repeat([]byte("z"), MaxRecord*3/2))
	ring.Write([]byte("two\nlines"))
	records, _ := ring.Records()
	if len(records) != 2 || len(records[0]) != MaxRecord || !bytes.HasSuffix(records[0], []byte(" [cut]")) {
		t.Fatalf("records %d, first %d bytes", len(records), len(records[0]))
	}
	if string(records[1]) != "two lines" {
		t.Fatalf("second %q", records[1])
	}
}

// A ring of another size or with a broken header starts empty, so none of its old bytes passes as a record.
func TestARingWithABrokenHeaderOrAnotherSizeStartsEmpty(t *testing.T) {
	headers := []string{
		"garbage",
		"agent-launcher-ring/v1 zzzzzzzzzzzzzzzz 0000000000000400",
		"agent-launcher-ring/v1 0000000000000000 zzzzzzzzzzzzzzzz",
		"agent-launcher-ring/v1 0000000000000800 0000000000000400",
		"other-ring/v1 0000000000000000 0000000000000400",
	}
	for _, header := range headers {
		path := filepath.Join(t.TempDir(), "launcher.log")
		os.WriteFile(path, append([]byte(header+strings.Repeat(" ", HeaderSize-len(header)-1)+"\n"),
			[]byte(strings.Repeat("old record\n", 100))...), 0o600)
		ring, err := Open(path, 1024)
		if err != nil {
			t.Fatal(err)
		}
		if records, _ := ring.Records(); len(records) != 0 {
			t.Errorf("%q: old bytes passed as %d records", header, len(records))
		}
		ring.Close()
	}
	// the same ring opened with another size
	path := filepath.Join(t.TempDir(), "launcher.log")
	ring, _ := Open(path, 1024)
	ring.Write([]byte("a record"))
	ring.Close()
	again, _ := Open(path, 2048)
	if records, _ := again.Records(); len(records) != 0 {
		t.Fatalf("a ring of another size kept %q", records)
	}
	if size, _ := again.FileSize(); size != HeaderSize+2048 {
		t.Fatalf("size %d", size)
	}
	again.Close()
}

func TestARingThatCannotBeOpenedOrIsClosedFails(t *testing.T) {
	if _, err := Open(filepath.Join(t.TempDir(), "missing", "launcher.log"), 1024); err == nil {
		t.Fatal("a ring in a missing directory")
	}
	fifo := filepath.Join(t.TempDir(), "fifo")
	if err := syscall.Mkfifo(fifo, 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := Open(fifo, 1024); err == nil {
		t.Fatal("a ring that cannot take its size")
	}
	ring, _ := Open(filepath.Join(t.TempDir(), "launcher.log"), 1024)
	ring.Close()
	if ring.Write([]byte("x")) == nil || ring.Sync() == nil {
		t.Fatal("a closed ring was written")
	}
	if _, err := ring.Records(); err == nil {
		t.Fatal("a closed ring was read")
	}
	if _, err := ring.FileSize(); err == nil {
		t.Fatal("a closed ring has a size")
	}
}

func TestAnEmptyRingHasNoRecordsAndASmallRingIsRefused(t *testing.T) {
	ring, _ := Open(filepath.Join(t.TempDir(), "launcher.log"), 2048)
	if records, _ := ring.Records(); len(records) != 0 {
		t.Fatalf("records %q", records)
	}
	if _, err := Open(filepath.Join(t.TempDir(), "small.log"), 10); err == nil {
		t.Fatal("a ring of 10 bytes was opened")
	}
}

// An empty record is a line feed alone and no record: Records skips it and keeps the records around it.
func TestAnEmptyRecordIsNoRecord(t *testing.T) {
	ring, err := Open(filepath.Join(t.TempDir(), "launcher.log"), 1024)
	if err != nil {
		t.Fatal(err)
	}
	defer ring.Close()
	for _, record := range []string{"before", "", "after"} {
		if err := ring.Write([]byte(record)); err != nil {
			t.Fatal(err)
		}
	}
	records, err := ring.Records()
	if err != nil || len(records) != 2 || string(records[0]) != "before" || string(records[1]) != "after" {
		t.Fatalf("records %q: %v", records, err)
	}
}

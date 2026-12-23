package identity

// L6 and D-2020-16 (ADR-2020 section 6): the first act of main is setgroups with an empty list, setgid and setuid to
// the configured numeric IDs; afterwards the real, effective and saved IDs are that account's, the supplementary groups
// are empty and a setuid(0) fails; and no other call in the source changes the identity.

import (
	"encoding/json"
	"errors"
	"go/ast"
	"go/parser"
	"go/token"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
)

const root = "../.."

func parse(t *testing.T, path string) *ast.File {
	t.Helper()
	file, err := parser.ParseFile(token.NewFileSet(), path, nil, 0)
	if err != nil {
		t.Fatal(err)
	}
	return file
}

func function(file *ast.File, name string) *ast.FuncDecl {
	for _, decl := range file.Decls {
		if fn, ok := decl.(*ast.FuncDecl); ok && fn.Recv == nil && fn.Name.Name == name {
			return fn
		}
	}
	return nil
}

func selector(expr ast.Expr) string {
	if sel, ok := expr.(*ast.SelectorExpr); ok {
		if pkg, ok := sel.X.(*ast.Ident); ok {
			return pkg.Name + "." + sel.Sel.Name
		}
	}
	return ""
}

// firstCall is the call of a statement `f(...)`, `x := f(...)` or `if err := f(...); ...`.
func firstCall(stmt ast.Stmt) *ast.CallExpr {
	switch s := stmt.(type) {
	case *ast.IfStmt:
		if s.Init != nil {
			return firstCall(s.Init)
		}
	case *ast.AssignStmt:
		if len(s.Rhs) == 1 {
			call, _ := s.Rhs[0].(*ast.CallExpr)
			return call
		}
	case *ast.ExprStmt:
		call, _ := s.X.(*ast.CallExpr)
		return call
	}
	return nil
}

func TestTheFirstActOfMainIsTheDropToTheConfiguredNumericIDs(t *testing.T) {
	main := function(parse(t, filepath.Join(root, "cmd/agent-launcher/main.go")), "main")
	if main == nil || len(main.Body.List) == 0 {
		t.Fatal("cmd/agent-launcher/main.go has no main with a body")
	}
	call := firstCall(main.Body.List[0])
	if call == nil || selector(call.Fun) != "identity.Drop" {
		t.Fatalf("the first statement of main is no call of identity.Drop")
	}
	if len(call.Args) != 2 || selector(call.Args[0]) != "config.UID" || selector(call.Args[1]) != "config.GID" {
		t.Fatalf("identity.Drop is not called with config.UID and config.GID")
	}
}

func TestDropCallsSetgroupsEmptyThenSetgidThenSetuid(t *testing.T) {
	drop := function(parse(t, "drop.go"), "Drop")
	var order []string
	var groups ast.Expr
	ast.Inspect(drop.Body, func(node ast.Node) bool {
		if call, ok := node.(*ast.CallExpr); ok {
			name := selector(call.Fun)
			if strings.HasPrefix(name, "syscall.Set") {
				order = append(order, name)
				if name == "syscall.Setgroups" && len(call.Args) == 1 {
					groups = call.Args[0]
				}
			}
		}
		return true
	})
	if strings.Join(order, " ") != "syscall.Setgroups syscall.Setgid syscall.Setuid" {
		t.Fatalf("Drop changes the identity in the order %v", order)
	}
	literal, ok := groups.(*ast.CompositeLit)
	if !ok || len(literal.Elts) != 0 {
		t.Fatal("Drop calls setgroups with something else than an empty list")
	}
}

// identityCalls are the calls that change or could change a process's identity.
var identityCalls = []string{
	"syscall.Setuid", "syscall.Setgid", "syscall.Seteuid", "syscall.Setegid", "syscall.Setreuid", "syscall.Setregid",
	"syscall.Setresuid", "syscall.Setresgid", "syscall.Setgroups", "syscall.Syscall", "syscall.Syscall6",
	"syscall.RawSyscall", "syscall.RawSyscall6", "syscall.AllThreadsSyscall", "syscall.AllThreadsSyscall6",
}

func TestNoOtherCallInTheSourceChangesTheIdentity(t *testing.T) {
	err := filepath.WalkDir(root, func(path string, entry fs.DirEntry, err error) error {
		if err != nil || entry.IsDir() || !strings.HasSuffix(path, ".go") || strings.HasSuffix(path, "_test.go") {
			return err
		}
		ast.Inspect(parse(t, path), func(node ast.Node) bool {
			call, ok := node.(*ast.CallExpr)
			if !ok {
				return true
			}
			name := selector(call.Fun)
			for _, forbidden := range identityCalls {
				if name == forbidden && filepath.Clean(path) != filepath.Clean(filepath.Join(root, "internal/identity/drop.go")) {
					t.Errorf("%s calls %s", path, name)
				}
			}
			return true
		})
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
}

// Without root the drop fails at its first step and changes nothing; Verify refuses IDs the process does not have.
func TestADropWithoutRootFailsAndVerifyRefusesOtherIDs(t *testing.T) {
	if os.Getuid() == 0 {
		t.Skip("as root the drop succeeds (TestDropAsRoot)")
	}
	uid, gid := os.Getuid(), os.Getgid()
	if err := Drop(uid+1, gid+1); err == nil || !strings.Contains(err.Error(), "setgroups") {
		t.Fatalf("%v", err)
	}
	if os.Getuid() != uid || os.Getgid() != gid {
		t.Fatal("a failed drop changed the identity")
	}
	if err := Verify(uid+1, gid); err == nil || !strings.Contains(err.Error(), "real/effective") {
		t.Fatalf("%v", err)
	}
	// its own IDs: a supplementary group of the test account is named, else it passes; root never comes back
	if err := Verify(uid, gid); err != nil && (errors.Is(err, ErrRegained) || !strings.Contains(err.Error(), "supplementary")) {
		t.Fatalf("%v", err)
	}
}

func TestDropRefusesRootAndNonPositiveIDs(t *testing.T) {
	for _, ids := range [][2]int{{0, 470}, {470, 0}, {-1, 470}} {
		if err := Drop(ids[0], ids[1]); err == nil {
			t.Fatalf("Drop(%d, %d) was accepted", ids[0], ids[1])
		}
	}
}

// dropped is what the child process reports after the drop.
type dropped struct {
	Err          string `json:"err"`
	Real, Eff    int
	Saved        int
	Gid, Egid    int
	Groups       []int
	RootRegained bool
}

const childEnv = "LAUNCHER_IDENTITY_CHILD"

// The drop itself needs root: CI runs this test once more as root (Makefile `launcher-check`); as another user it
// skips. The drop runs in a child process, so the test process keeps its identity.
func TestDropAsRoot(t *testing.T) {
	if os.Getenv(childEnv) != "" {
		child()
		return
	}
	if os.Getuid() != 0 {
		t.Skip("the drop needs root: make launcher-check runs this test as root")
	}
	command := exec.Command(os.Args[0], "-test.run=^TestDropAsRoot$")
	command.Env = append(os.Environ(), childEnv+"=1")
	out, err := command.Output()
	if err != nil {
		t.Fatalf("child: %v\n%s", err, out)
	}
	line := out[:strings.IndexByte(string(out), '\n')+1]
	var got dropped
	if err := json.Unmarshal(line, &got); err != nil {
		t.Fatalf("child answered %q: %v", out, err)
	}
	const id = 65534
	if got.Err != "" || got.Real != id || got.Eff != id || got.Saved != id || got.Gid != id || got.Egid != id {
		t.Fatalf("after the drop: %+v", got)
	}
	for _, group := range got.Groups {
		if group != id {
			t.Fatalf("supplementary groups left: %v", got.Groups)
		}
	}
	if got.RootRegained {
		t.Fatal("setuid(0) succeeded after the drop")
	}
}

func child() {
	const id = 65534
	report := dropped{}
	if err := Drop(id, id); err != nil {
		report.Err = err.Error()
	}
	report.Real, report.Eff, report.Gid, report.Egid = syscall.Getuid(), syscall.Geteuid(), syscall.Getgid(), syscall.Getegid()
	report.Saved = savedUID()
	report.Groups, _ = syscall.Getgroups()
	report.RootRegained = syscall.Setuid(0) == nil
	line, _ := json.Marshal(report)
	os.Stdout.Write(append(line, '\n'))
	os.Exit(0)
}

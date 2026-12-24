package identity

// L6 and D-2020-16 (ADR-2020 section 6): the first act of main is setgroups with an empty list, setgid and setuid to
// the configured numeric IDs; afterwards the real, effective and saved IDs are that account's, the supplementary groups
// are empty and a setuid(0) fails; and no other call in the source changes the identity.

import (
	"encoding/json"
	"errors"
	"fmt"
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

// called is the name of the function a call calls: `f` or `pkg.f`.
func called(call *ast.CallExpr) string {
	if ident, ok := call.Fun.(*ast.Ident); ok {
		return ident.Name
	}
	return selector(call.Fun)
}

func TestDropCallsSetgroupsEmptyThenSetgidThenSetuid(t *testing.T) {
	drop := function(parse(t, "drop.go"), "Drop")
	var order []string
	var groups ast.Expr
	ast.Inspect(drop.Body, func(node ast.Node) bool {
		if call, ok := node.(*ast.CallExpr); ok {
			name := called(call)
			if strings.HasPrefix(name, "set") || strings.HasPrefix(name, "syscall.Set") {
				order = append(order, name)
				if name == "setgroups" && len(call.Args) == 1 {
					groups = call.Args[0]
				}
			}
		}
		return true
	})
	if strings.Join(order, " ") != "setgroups setgid setuid" {
		t.Fatalf("Drop changes the identity in the order %v", order)
	}
	literal, ok := groups.(*ast.CompositeLit)
	if !ok || len(literal.Elts) != 0 {
		t.Fatal("Drop calls setgroups with something else than an empty list")
	}
}

// seams are the system calls of drop.go the tests replace, by the real call each one is.
var seams = map[string]string{
	"setgroups": "syscall.Setgroups",
	"setgid":    "syscall.Setgid",
	"setuid":    "syscall.Setuid",
	"getgroups": "syscall.Getgroups",
}

// writes are the places of file that set one of the seams, each as "<operator> <name>": an assignment (=, := or an
// op-assign), an increment or decrement, or the address taken with &.
func writes(file *ast.File) []string {
	var found []string
	seam := func(expr ast.Expr) string {
		if ident, ok := expr.(*ast.Ident); ok && seams[ident.Name] != "" {
			return ident.Name
		}
		return ""
	}
	ast.Inspect(file, func(node ast.Node) bool {
		switch n := node.(type) {
		case *ast.AssignStmt:
			for _, target := range n.Lhs {
				if name := seam(target); name != "" {
					found = append(found, n.Tok.String()+" "+name)
				}
			}
		case *ast.IncDecStmt:
			if name := seam(n.X); name != "" {
				found = append(found, n.Tok.String()+" "+name)
			}
		case *ast.UnaryExpr:
			if name := seam(n.X); n.Op == token.AND && name != "" {
				found = append(found, "& "+name)
			}
		}
		return true
	})
	return found
}

// writing sets each seam once in every form writes knows, beside statements that set or take nothing of them.
const writing = `package identity

func f() {
	setgroups = nil
	setgid := nil
	setuid += 1
	getgroups++
	keep(&setuid)
	other = 1
	value.field = 2
	keep(&other, -count)
}
`

// writes finds every form of setting a seam, and nothing else.
func TestWritesFindsEveryWayOfSettingASystemCallOfTheDrop(t *testing.T) {
	file, err := parser.ParseFile(token.NewFileSet(), "writing.go", writing, 0)
	if err != nil {
		t.Fatal(err)
	}
	want := "= setgroups|:= setgid|+= setuid|++ getgroups|& setuid"
	if got := strings.Join(writes(file), "|"); got != want {
		t.Fatalf("writes found %q, not %q", got, want)
	}
}

// The system calls of the drop are the real ones unless a test replaces them: drop.go declares each with its syscall
// function, and no Go source of the package but its tests sets one (writes: an assignment, an increment or decrement,
// or its address taken); unexported, they cannot be set from outside the package, so only a test of it sets them.
func TestTheSystemCallsOfTheDropAreTheRealOnes(t *testing.T) {
	entries, err := os.ReadDir(".")
	if err != nil {
		t.Fatal(err)
	}
	var sources []string
	for _, entry := range entries {
		name := entry.Name()
		if !entry.IsDir() && strings.HasSuffix(name, ".go") && !strings.HasSuffix(name, "_test.go") {
			sources = append(sources, name)
		}
	}
	if len(sources) == 0 {
		t.Fatal("the package directory holds no Go source")
	}
	for _, source := range sources {
		if found := writes(parse(t, source)); len(found) != 0 {
			t.Errorf("%s sets the system calls of the drop: %v", source, found)
		}
	}
	file := parse(t, "drop.go")
	declared := map[string]string{}
	for _, decl := range file.Decls {
		gen, ok := decl.(*ast.GenDecl)
		if !ok || gen.Tok != token.VAR {
			continue
		}
		for _, spec := range gen.Specs {
			value, ok := spec.(*ast.ValueSpec)
			if !ok || len(value.Names) != len(value.Values) {
				continue
			}
			for i, name := range value.Names {
				declared[name.Name] = selector(value.Values[i])
			}
		}
	}
	for name, want := range seams {
		if declared[name] != want {
			t.Errorf("%s is declared as %q, not %s", name, declared[name], want)
		}
	}
}

// replace sets one system call of the drop for one test and restores it afterwards (as lima's tests replace theirs).
func replace[T any](t *testing.T, variable *T, value T) {
	t.Helper()
	saved := *variable
	*variable = value
	t.Cleanup(func() { *variable = saved })
}

// errRefused is the refusal of a replaced system call.
var errRefused = errors.New("refused by the test")

// A setgid or setuid that fails after a successful setgroups ends the drop with that step's error, and no later step
// runs: the steps are counted by replaced system calls, so the test needs no root and changes no identity.
func TestADropThatFailsAfterSetgroupsEndsAtThatStep(t *testing.T) {
	cases := []struct{ failing, want, calls string }{
		{"setgid", "identity: setgid 470: refused by the test", "setgroups [] setgid 470"},
		{"setuid", "identity: setuid 470: refused by the test", "setgroups [] setgid 470 setuid 470"},
	}
	for _, c := range cases {
		var calls []string
		answer := func(name string) error {
			if name == c.failing {
				return errRefused
			}
			return nil
		}
		replace(t, &setgroups, func(groups []int) error {
			calls = append(calls, fmt.Sprintf("setgroups %v", groups))
			return answer("setgroups")
		})
		replace(t, &setgid, func(gid int) error {
			calls = append(calls, fmt.Sprintf("setgid %d", gid))
			return answer("setgid")
		})
		replace(t, &setuid, func(uid int) error {
			calls = append(calls, fmt.Sprintf("setuid %d", uid))
			return answer("setuid")
		})
		replace(t, &getgroups, func() ([]int, error) {
			calls = append(calls, "getgroups")
			return nil, nil
		})
		err := Drop(470, 470)
		if !errors.Is(err, errRefused) {
			t.Fatalf("%s: %v", c.failing, err)
		}
		if err.Error() != c.want {
			t.Fatalf("%s: %q, not %q", c.failing, err.Error(), c.want)
		}
		if got := strings.Join(calls, " "); got != c.calls {
			t.Fatalf("%s: the calls were %q, not %q", c.failing, got, c.calls)
		}
	}
}

// ownIDs are the test process's IDs, which Verify's first check compares; a test whose effective IDs are not its real
// ones (a set-ID binary) skips.
func ownIDs(t *testing.T) (int, int) {
	t.Helper()
	if os.Getuid() != os.Geteuid() || os.Getgid() != os.Getegid() {
		t.Skip("the effective IDs of the test differ from its real ones")
	}
	return os.Getuid(), os.Getgid()
}

// A getgroups that fails ends Verify with its error before the probe of root; a supplementary group other than the
// effective one is named; a probe that regains root ends it with ErrRegained, and a refused probe passes.
func TestVerifyRefusesAFailedGetgroupsAGroupLeftAndARegainedRoot(t *testing.T) {
	uid, gid := ownIDs(t)
	var probed []int
	replace(t, &setuid, func(id int) error {
		probed = append(probed, id)
		return errRefused
	})
	replace(t, &getgroups, func() ([]int, error) { return nil, errRefused })
	err := Verify(uid, gid)
	if !errors.Is(err, errRefused) {
		t.Fatalf("a failed getgroups: %v", err)
	}
	if !strings.HasPrefix(err.Error(), "identity: getgroups: ") {
		t.Fatalf("a failed getgroups: %q", err.Error())
	}
	if len(probed) != 0 {
		t.Fatalf("root was probed after a failed getgroups: %v", probed)
	}
	replace(t, &getgroups, func() ([]int, error) { return []int{gid, gid + 1}, nil })
	if err := Verify(uid, gid); err == nil || !strings.Contains(err.Error(), "supplementary group") {
		t.Fatalf("a group left: %v", err)
	}
	replace(t, &getgroups, func() ([]int, error) { return []int{gid}, nil })
	if err := Verify(uid, gid); err != nil {
		t.Fatalf("a refused probe: %v", err)
	}
	replace(t, &setuid, func(id int) error {
		probed = append(probed, id)
		return nil
	})
	if err := Verify(uid, gid); !errors.Is(err, ErrRegained) {
		t.Fatalf("a regained root: %v", err)
	}
	if len(probed) != 2 || probed[0] != 0 || probed[1] != 0 {
		t.Fatalf("the probes of root were %v, not setuid(0) twice", probed)
	}
}

// A drop whose steps all succeed ends with Verify: the empty setgroups, setgid and setuid to the given IDs, then the
// probe of root, which a dropped process is refused. The process's own IDs stand for the launcher account's, so the
// test needs no root and changes no identity.
func TestADropWhoseStepsSucceedEndsVerified(t *testing.T) {
	uid, gid := ownIDs(t)
	if uid <= 0 || gid <= 0 {
		t.Skip("Drop refuses the IDs of root (TestDropRefusesRootAndNonPositiveIDs)")
	}
	var calls []string
	replace(t, &setgroups, func(groups []int) error {
		calls = append(calls, fmt.Sprintf("setgroups %v", groups))
		return nil
	})
	replace(t, &setgid, func(id int) error {
		calls = append(calls, fmt.Sprintf("setgid %d", id))
		return nil
	})
	replace(t, &setuid, func(id int) error {
		calls = append(calls, fmt.Sprintf("setuid %d", id))
		if id == 0 {
			return errRefused
		}
		return nil
	})
	replace(t, &getgroups, func() ([]int, error) { return []int{gid}, nil })
	if err := Drop(uid, gid); err != nil {
		t.Fatalf("a drop whose steps succeed: %v", err)
	}
	want := fmt.Sprintf("setgroups [] setgid %d setuid %d setuid 0", gid, uid)
	if got := strings.Join(calls, " "); got != want {
		t.Fatalf("the calls were %q, not %q", got, want)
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

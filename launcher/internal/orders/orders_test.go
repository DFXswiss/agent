package orders

// L8 (ADR-2020 section 6): an unknown kind, an unsigned order and an order outside the schema are refused. The orders
// of testdata/vectors.json are signed by the hub's own code (tests/platform/launcher/test_order_vectors.py).

import (
	"crypto/ed25519"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"os"
	"strings"
	"testing"
	"time"
)

type vectorFile struct {
	HubKey       string `json:"hub_key"`
	HubSeed      string `json:"hub_seed"`
	DeviceID     string `json:"device_id"`
	Now          string `json:"now"`
	AfterExpiry  string `json:"after_expiry"`
	SignedPrefix string `json:"signed_prefix"`
	Orders       []struct {
		Name  string          `json:"name"`
		Order json.RawMessage `json:"order"`
	} `json:"orders"`
}

type fixture struct {
	file   vectorFile
	key    ed25519.PublicKey
	signer ed25519.PrivateKey
	now    time.Time
	raw    map[string][]byte
}

func load(t *testing.T) fixture {
	t.Helper()
	data, err := os.ReadFile("testdata/vectors.json")
	if err != nil {
		t.Fatal(err)
	}
	var f fixture
	if err := json.Unmarshal(data, &f.file); err != nil {
		t.Fatal(err)
	}
	public, _ := base64.RawURLEncoding.DecodeString(f.file.HubKey)
	seed, _ := hex.DecodeString(f.file.HubSeed)
	f.key, f.signer = ed25519.PublicKey(public), ed25519.NewKeyFromSeed(seed)
	f.now, _ = time.Parse(TimeLayout, f.file.Now)
	f.raw = map[string][]byte{}
	for _, item := range f.file.Orders {
		f.raw[item.Name] = item.Order
	}
	if f.file.SignedPrefix != SignedPrefix {
		t.Fatalf("the hub signs with the prefix %q", f.file.SignedPrefix)
	}
	return f
}

// resign changes the order with edit and signs it again with the test key, so only the schema can refuse it.
func (f fixture) resign(t *testing.T, name string, edit func(map[string]any)) []byte {
	t.Helper()
	value, err := decodeStrict(f.raw[name])
	if err != nil {
		t.Fatal(err)
	}
	object := value.(map[string]any)
	edit(object)
	delete(object, "sig")
	delete(object, "key_id")
	body, err := canonical(object)
	if err != nil {
		t.Fatal(err)
	}
	object["key_id"] = "hub-test-1"
	object["sig"] = base64.RawURLEncoding.EncodeToString(ed25519.Sign(f.signer, append([]byte(SignedPrefix), body...)))
	out, _ := json.Marshal(object)
	return out
}

func TestTheHubsSignedOrdersAreAccepted(t *testing.T) {
	f := load(t)
	start, fault := Parse(f.raw["start"], f.file.DeviceID, f.key, f.now)
	if fault != "" {
		t.Fatalf("start refused: %s", fault)
	}
	if start.Kind != "start" || start.Start.VMID != "vm-0000abcd" || start.Start.CPUs != 2 || start.Start.MemoryMiB != 4096 ||
		start.Start.DiskGiB != 40 || start.Start.Image.Size != 1048576 || start.Start.Image.SHA256 != strings.Repeat("ab", 32) ||
		!strings.HasPrefix(decode(t, start.Start.BootB64u), "#cloud-config\n") || start.ID != ID(f.raw["start"]) ||
		start.Target() != "vm-0000abcd" {
		t.Fatalf("start read as %+v", start.Start)
	}
	// the reserve is the one the hub signed, applied as it is
	var signed struct {
		Params struct {
			ReserveGiB int `json:"reserve_gib"`
		} `json:"params"`
	}
	if err := json.Unmarshal(f.raw["start"], &signed); err != nil || signed.Params.ReserveGiB < 1 ||
		start.Start.ReserveGiB != signed.Params.ReserveGiB || start.Start.ReserveBytes() != uint64(signed.Params.ReserveGiB)<<30 {
		t.Fatalf("the reserve %d was read as %d", signed.Params.ReserveGiB, start.Start.ReserveGiB)
	}
	stop, fault := Parse(f.raw["stop"], f.file.DeviceID, f.key, f.now)
	if fault != "" || stop.VMID != "vm-0000abcd" || stop.Target() != "vm-0000abcd" {
		t.Fatalf("stop %v %s", stop, fault)
	}
	vm, fault := Parse(f.raw["delete_vm"], f.file.DeviceID, f.key, f.now)
	if fault != "" || vm.VMID != "vm-0000abcd" || vm.ImageSHA256 != "" {
		t.Fatalf("delete vm %v %s", vm, fault)
	}
	image, fault := Parse(f.raw["delete_image"], f.file.DeviceID, f.key, f.now)
	if fault != "" || image.ImageSHA256 != strings.Repeat("ab", 32) || image.Target() != "image:"+image.ImageSHA256 {
		t.Fatalf("delete image %v %s", image, fault)
	}
}

func decode(t *testing.T, text string) string {
	t.Helper()
	raw, err := base64.RawURLEncoding.Strict().DecodeString(text)
	if err != nil {
		t.Fatal(err)
	}
	return string(raw)
}

// A start whose image names the address to fetch it from, signed by the hub's own code
// (tests/platform/launcher/test_order_vectors.py), is accepted with that address (`$defs/start_image`, ML-05); a start
// without one has none, and an address of the longest length passes while one byte more is refused `schema`.
func TestAStartWithAnImageAddressIsAcceptedWithIt(t *testing.T) {
	f := load(t)
	start, fault := Parse(f.raw["start_with_address"], f.file.DeviceID, f.key, f.now)
	want := "https://executor.example/archive/v1/images/" + strings.Repeat("ab", 32)
	if fault != "" || start.Start.Image.Address != want || start.Start.VMID != "vm-0000abce" {
		t.Fatalf("%v %q", start, fault)
	}
	if plain, fault := Parse(f.raw["start"], f.file.DeviceID, f.key, f.now); fault != "" || plain.Start.Image.Address != "" {
		t.Fatalf("a start without an address read as %v %q", plain, fault)
	}
	for length, expected := range map[int]Fault{maxAddress: "", maxAddress + 1: Schema} {
		address := "https://x/" + strings.Repeat("a", length-len("https://x/"))
		raw := f.resign(t, "start", func(o map[string]any) {
			o["params"].(map[string]any)["image"].(map[string]any)["address"] = address
		})
		if _, fault := Parse(raw, f.file.DeviceID, f.key, f.now); fault != expected {
			t.Errorf("an address of %d bytes gave %q", length, fault)
		}
	}
}

// Boot data of any bytes pass: the launcher checks only the pattern and the length of their b64u and decodes nothing.
func TestBootDataOfAnyBytesAreAcceptedUnchanged(t *testing.T) {
	f := load(t)
	for _, boot := range [][]byte{{0xff}, {0x00, 0x01, 0x02}, []byte("\x80\xfe text"), make([]byte, BootMax)} {
		encoded := base64.RawURLEncoding.EncodeToString(boot)
		raw := f.resign(t, "start", func(o map[string]any) { o["params"].(map[string]any)["boot"] = encoded })
		start, fault := Parse(raw, f.file.DeviceID, f.key, f.now)
		if fault != "" || start.Start.BootB64u != encoded || decode(t, start.Start.BootB64u) != string(boot) {
			t.Fatalf("boot of %d bytes: %s", len(boot), fault)
		}
	}
}

func TestAnOrderOfAnotherKindIsRefusedOrderUnknown(t *testing.T) {
	f := load(t)
	if _, fault := Parse(f.raw["unknown_kind"], f.file.DeviceID, f.key, f.now); fault != OrderUnknown {
		t.Fatalf("an unknown kind gave %q", fault)
	}
}

func TestAnUnsignedOrTamperedOrderIsRefusedSignature(t *testing.T) {
	f := load(t)
	var object map[string]any
	_ = json.Unmarshal(f.raw["stop"], &object)
	cases := map[string]func(map[string]any){
		"no signature": func(o map[string]any) { delete(o, "sig") },
		"no key":       func(o map[string]any) { delete(o, "key_id") },
		"other vm":     func(o map[string]any) { o["params"] = map[string]any{"vm_id": "vm-ffffffff"} },
		"later expiry": func(o map[string]any) { o["expires_at"] = "2027-01-01T00:00:00.000Z" },
		"bad sig":      func(o map[string]any) { o["sig"] = strings.Repeat("A", 85) + "A" },
	}
	for name, edit := range cases {
		copied := map[string]any{}
		for key, value := range object {
			copied[key] = value
		}
		edit(copied)
		raw, _ := json.Marshal(copied)
		if _, fault := Parse(raw, f.file.DeviceID, f.key, f.now); fault != Signature {
			t.Errorf("%s gave %q", name, fault)
		}
	}
	other := ed25519.NewKeyFromSeed(make([]byte, 32)).Public().(ed25519.PublicKey)
	if _, fault := Parse(f.raw["start"], f.file.DeviceID, other, f.now); fault != Signature {
		t.Fatalf("an order of another key gave %q", fault)
	}
}

func TestAnOrderOutsideTheSchemaIsRefusedSchemaEvenWhenSigned(t *testing.T) {
	f := load(t)
	params := func(edit func(map[string]any)) func(map[string]any) {
		return func(o map[string]any) { edit(o["params"].(map[string]any)) }
	}
	renamed := func(o map[string]any) {
		o["created"] = o["created_at"]
		delete(o, "created_at")
	}
	cases := map[string]struct {
		name string
		edit func(map[string]any)
	}{
		"extra field":    {"stop", func(o map[string]any) { o["note"] = "x" }},
		"extra param":    {"stop", params(func(p map[string]any) { p["force"] = true })},
		"bad vm id":      {"stop", params(func(p map[string]any) { p["vm_id"] = "vm-XYZ" })},
		"cpus 3":         {"start", params(func(p map[string]any) { p["cpus"] = json.Number("3") })},
		"memory small":   {"start", params(func(p map[string]any) { p["memory_mib"] = json.Number("512") })},
		"disk zero":      {"start", params(func(p map[string]any) { p["disk_gib"] = json.Number("0") })},
		"no reserve":     {"start", params(func(p map[string]any) { delete(p, "reserve_gib") })},
		"reserve zero":   {"start", params(func(p map[string]any) { p["reserve_gib"] = json.Number("0") })},
		"reserve large":  {"start", params(func(p map[string]any) { p["reserve_gib"] = json.Number("4097") })},
		"reserve text":   {"start", params(func(p map[string]any) { p["reserve_gib"] = "8" })},
		"network":        {"start", params(func(p map[string]any) { p["network"] = "host" })},
		"no boot":        {"start", params(func(p map[string]any) { delete(p, "boot") })},
		"boot not b64u":  {"start", params(func(p map[string]any) { p["boot"] = "a b" })},
		"boot too long":  {"start", params(func(p map[string]any) { p["boot"] = strings.Repeat("A", 21848) })},
		"image extra":    {"start", params(func(p map[string]any) { p["image"].(map[string]any)["url"] = "https://x" })},
		"address http":   {"start", params(func(p map[string]any) { p["image"].(map[string]any)["address"] = "http://x/i" })},
		"address null":   {"start", params(func(p map[string]any) { p["image"].(map[string]any)["address"] = nil })},
		"address quote":  {"start", params(func(p map[string]any) { p["image"].(map[string]any)["address"] = "https://x/\"" })},
		"address empty":  {"start", params(func(p map[string]any) { p["image"].(map[string]any)["address"] = "https://" })},
		"both targets":   {"delete_vm", params(func(p map[string]any) { p["image_sha256"] = strings.Repeat("ab", 32) })},
		"other device":   {"stop", func(o map[string]any) { o["device_id"] = "0193002d-0000-7000-8000-000000000999" }},
		"bad time":       {"stop", func(o map[string]any) { o["created_at"] = "2026-12-23T12:00:00Z" }},
		"other schema":   {"stop", func(o map[string]any) { o["schema"] = "launcher-order/v2" }},
		"kind no string": {"stop", func(o map[string]any) { o["kind"] = json.Number("1") }},
		"renamed field":  {"stop", renamed},
		"no such day":    {"stop", func(o map[string]any) { o["created_at"] = "2026-02-30T12:00:00.000Z" }},
		"boot empty":     {"start", params(func(p map[string]any) { p["boot"] = "" })},
	}
	for label, c := range cases {
		raw := f.resign(t, c.name, c.edit)
		if _, fault := Parse(raw, f.file.DeviceID, f.key, f.now); fault != Schema {
			t.Errorf("%s gave %q", label, fault)
		}
	}
	if _, fault := Parse([]byte(`{"id":"x","id":"y"}`), f.file.DeviceID, f.key, f.now); fault != Schema {
		t.Fatalf("a repeated key gave %q", fault)
	}
	if ID([]byte(`[1]`)) != "" || ID([]byte(`{"id":"not-a-uuid"}`)) != "" || ID([]byte(`{`)) != "" {
		t.Fatal("an order without a valid ID must have none")
	}
	if !ValidID("0193002d-0000-7000-8000-000000000042") || ValidID("0193002d-0000-4000-8000-000000000042") || ValidID("") {
		t.Fatal("ValidID accepts UUIDv7 only")
	}
}

func TestAnOrderFetchedAfterItsExpiryIsRefusedOrderExpired(t *testing.T) {
	f := load(t)
	after, _ := time.Parse(TimeLayout, f.file.AfterExpiry)
	if _, fault := Parse(f.raw["stop"], f.file.DeviceID, f.key, after); fault != OrderExpired {
		t.Fatalf("an expired order gave %q", fault)
	}
}

func TestCanonicalJSONMatchesTheHubs(t *testing.T) {
	value, _ := decodeStrict([]byte(`{"b":1,"a":"x\"y\\z/<>&","c":[true,null,-5],"d":{}}`))
	got, err := canonical(value)
	if err != nil || string(got) != `{"a":"x\"y\\z/<>&","b":1,"c":[true,null,-5],"d":{}}` {
		t.Fatalf("%s %v", got, err)
	}
	for _, malformed := range []string{`{"a":1`, `[1`, `{1:2}`, `[[[[[[[[[[1]]]]]]]]]]`, `{} {}`, `[1,]`, ``,
		`{"a":[1,]}`} {
		if _, err := decodeStrict([]byte(malformed)); err == nil {
			t.Errorf("%q was read", malformed)
		}
	}
	if _, err := canonical(struct{}{}); err == nil {
		t.Error("a value of no JSON type was written")
	}
	for _, refused := range []string{`{"a":"é"}`, `{"é":1}`, `{"a":1.5}`, `{"a":9007199254740992}`, `{"a":"\t"}`, `[1.5]`} {
		value, err := decodeStrict([]byte(refused))
		if err == nil {
			_, err = canonical(value)
		}
		if err == nil {
			t.Errorf("%s was written canonical", refused)
		}
	}
	key := ed25519.NewKeyFromSeed(make([]byte, 32))
	for _, refused := range []string{`{`, `[1]`, `{"a":1.5}`} {
		if _, err := Sign([]byte(refused), key, "hub-test-1"); err == nil {
			t.Errorf("%s was signed", refused)
		}
	}
	signed, err := Sign([]byte(`{"b":"x","a":2}`), key, "hub-test-1")
	value, _ = decodeStrict(signed)
	object, _ := value.(map[string]any)
	if err != nil || object["key_id"] != "hub-test-1" || object["sig"] == nil {
		t.Fatalf("%s %v", signed, err)
	}
}

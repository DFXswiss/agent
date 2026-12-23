// Package orders reads an order of the hub (ADR-2020 sections 3 and 4, L8; contracts/launcher/objects.json, order
// launcher-order/v1). The launcher checks the hub's signature, the closed schema, the device and the expiry before
// it acts, and refuses every other order with a closed fault: `signature` (a missing, malformed or wrong signature),
// `order_unknown` (a signed order of another kind), `schema` (anything outside the schema, or an order for another
// device) and `order_expired` (fetched after its expires_at). The signature is Ed25519 of the hub's key over
// `agent-launcher-order/v1` and a line feed followed by the canonical JSON of the order without key_id and sig.
package orders

import (
	"crypto/ed25519"
	"encoding/base64"
	"encoding/json"
	"net/url"
	"regexp"
	"strings"
	"time"
)

// Fault is a closed fault of a failed order (contracts/launcher/objects.json#/$defs/fault).
type Fault string

// The faults of the contract.
const (
	Deadline     Fault = "deadline"
	Signature    Fault = "signature"
	Schema       Fault = "schema"
	OrderUnknown Fault = "order_unknown"
	OrderExpired Fault = "order_expired"
	Budget       Fault = "budget"
	ImageFetch   Fault = "image_fetch"
	ImageDigest  Fault = "image_digest"
	Exists       Fault = "exists"
	NotFound     Fault = "not_found"
	Disk         Fault = "disk"
	Limactl      Fault = "limactl"
)

// Faults is the closed list in the contract's order.
var Faults = []Fault{Deadline, Signature, Schema, OrderUnknown, OrderExpired, Budget, ImageFetch, ImageDigest, Exists,
	NotFound, Disk, Limactl}

const (
	// SchemaOrder is the version of an order.
	SchemaOrder = "launcher-order/v1"
	// SignedPrefix is the domain of the hub's signature of an order (agent_hub.launcher.orders.SIGNED_PREFIX).
	SignedPrefix = "agent-launcher-order/v1\n"
	// BootMax is the largest boot data of a start in bytes (21,846 characters of b64u).
	BootMax = 16384
	// TimeLayout is the time form of the contract.
	TimeLayout = "2006-01-02T15:04:05.000Z"
)

var (
	uuidPattern   = regexp.MustCompile(`^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$`)
	timePattern   = regexp.MustCompile(`^[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]\.[0-9]{3}Z$`)
	vmPattern     = regexp.MustCompile(`^vm-[0-9a-f]{8}$`)
	shaPattern    = regexp.MustCompile(`^[0-9a-f]{64}$`)
	keyPattern    = regexp.MustCompile(`^[a-z0-9-]{1,64}$`)
	sigPattern    = regexp.MustCompile(`^[A-Za-z0-9_-]{85}[AQgw]$`)
	b64uPattern   = regexp.MustCompile(`^(?:[A-Za-z0-9_-]{4})*(?:[A-Za-z0-9_-][AQgw]|[A-Za-z0-9_-]{2}[AEIMQUYcgkosw048])?$`)
	cpusAllowed   = map[int64]bool{1: true, 2: true, 4: true, 8: true, 12: true, 16: true}
	orderKeys     = []string{"schema", "id", "device_id", "kind", "created_at", "expires_at", "params", "key_id", "sig"}
	startKeys     = []string{"vm_id", "image", "cpus", "memory_mib", "disk_gib", "network", "boot", "reserve_gib"}
	imageKeys     = []string{"sha256", "size_bytes"}
	addressKeys   = []string{"sha256", "size_bytes", "address"}
	maxImageBytes = int64(1) << 40
)

// AddressPattern is the image address of the contract (#2231, ML-05: `$defs/start_image` address, only a start
// order's image has one): https and 1 to 2,040 printable ASCII characters without a space, at most 2,048 characters in
// all. RE2 bounds a repetition at 1,000, so validAddress checks it by hand
// (tests/platform/launcher/test_order_vectors.py compares this text with the contract).
const AddressPattern = "^https://[!-~]{1,2040}$"

const (
	addressPrefix  = "https://"
	addressRestMax = 2040
)

// matchesAddressPattern is AddressPattern.
func matchesAddressPattern(text string) bool {
	rest, ok := strings.CutPrefix(text, addressPrefix)
	if !ok || len(rest) < 1 || len(rest) > addressRestMax {
		return false
	}
	for i := 0; i < len(rest); i++ {
		if rest[i] < '!' || rest[i] > '~' {
			return false
		}
	}
	return true
}

// Image is an image by its digest and size and, where the hub names one, the address it is fetched from.
type Image struct {
	SHA256  string `json:"sha256"`
	Size    int64  `json:"size_bytes"`
	Address string `json:"address,omitempty"`
}

// Start are the parameters of a start.
type Start struct {
	VMID      string
	Image     Image
	CPUs      int
	MemoryMiB int
	DiskGiB   int
	Network   string
	// BootB64u are the VM's boot data in the order's own encoding (b64u, checked by the contract's pattern and
	// length). The launcher never decodes or reads them: they pass to the VM unchanged and are not kept (D-2020-9).
	BootB64u string
	// ReserveGiB is the room that must stay free on the VM volume after the image's fetch, as the hub names it
	// (reserve_gib, agent_hub.launcher.orders.RESERVE_GIB); the launcher has no value of its own.
	ReserveGiB int
}

// ReserveBytes is the reserve of the start in bytes.
func (s *Start) ReserveBytes() uint64 { return uint64(s.ReserveGiB) << 30 }

// validAddress is an https address with a host and no user information or fragment.
func validAddress(text string) bool {
	if !matchesAddressPattern(text) {
		return false
	}
	parsed, err := url.Parse(text)
	return err == nil && parsed.Scheme == "https" && parsed.Host != "" && parsed.User == nil &&
		parsed.Fragment == "" && !strings.Contains(text, "#")
}

// Order is a checked order of one of the three kinds.
type Order struct {
	ID      string
	Kind    string
	Created time.Time
	Expires time.Time
	Start   *Start
	// VMID is the VM of a stop or a delete of a VM.
	VMID string
	// ImageSHA256 is the image of a delete of an image.
	ImageSHA256 string
}

// Target is what the order acts on, so two orders on the same VM or image never run at once.
func (o *Order) Target() string {
	switch {
	case o.Start != nil:
		return o.Start.VMID
	case o.VMID != "":
		return o.VMID
	}
	return "image:" + o.ImageSHA256
}

func exactKeys(object map[string]any, keys []string) bool {
	if len(object) != len(keys) {
		return false
	}
	for _, key := range keys {
		if _, ok := object[key]; !ok {
			return false
		}
	}
	return true
}

func text(object map[string]any, key string, pattern *regexp.Regexp) (string, bool) {
	value, ok := object[key].(string)
	return value, ok && pattern.MatchString(value)
}

func number(object map[string]any, key string, low, high int64) (int64, bool) {
	value, ok := object[key].(json.Number)
	if !ok {
		return 0, false
	}
	found, ok := integer(value)
	return found, ok && found >= low && found <= high
}

func instant(object map[string]any, key string) (time.Time, bool) {
	value, ok := text(object, key, timePattern)
	if !ok {
		return time.Time{}, false
	}
	moment, err := time.Parse(TimeLayout, value)
	return moment, err == nil
}

// ValidID is whether id is an order ID of the contract (a UUIDv7).
func ValidID(id string) bool { return uuidPattern.MatchString(id) }

// ID is the order's ID when the raw order names a valid one ("" else: no result can be posted for it).
func ID(raw []byte) string {
	value, err := decodeStrict(raw)
	if err != nil {
		return ""
	}
	object, _ := value.(map[string]any)
	id, ok := text(object, "id", uuidPattern)
	if !ok {
		return ""
	}
	return id
}

// Parse checks one order of the hub for the device deviceID at now. It returns the order, or the fault that refuses
// it (the order's ID, when valid, is ID(raw)).
func Parse(raw []byte, deviceID string, hubKey ed25519.PublicKey, now time.Time) (*Order, Fault) {
	value, err := decodeStrict(raw)
	object, isObject := value.(map[string]any)
	if err != nil || !isObject {
		return nil, Schema
	}
	// 1. the signature, before anything else of the order is believed
	keyID, okKey := text(object, "key_id", keyPattern)
	sigText, okSig := text(object, "sig", sigPattern)
	if !okKey || !okSig || keyID == "" {
		return nil, Signature
	}
	sig, err := base64.RawURLEncoding.Strict().DecodeString(sigText)
	if err != nil || len(sig) != ed25519.SignatureSize {
		return nil, Signature
	}
	unsigned := map[string]any{}
	for key, item := range object {
		if key != "key_id" && key != "sig" {
			unsigned[key] = item
		}
	}
	body, err := canonical(unsigned)
	if err != nil || len(hubKey) != ed25519.PublicKeySize || !ed25519.Verify(hubKey, append([]byte(SignedPrefix), body...), sig) {
		return nil, Signature
	}
	// 2. the kind: a signed order of a kind the launcher does not know
	if object["schema"] != SchemaOrder {
		return nil, Schema
	}
	kind, _ := object["kind"].(string)
	if kind != "start" && kind != "stop" && kind != "delete" {
		if _, isText := object["kind"].(string); isText {
			return nil, OrderUnknown
		}
		return nil, Schema
	}
	// 3. the closed schema
	if !exactKeys(object, orderKeys) {
		return nil, Schema
	}
	order := &Order{Kind: kind}
	var okID, okDevice, okCreated, okExpires bool
	var device string
	order.ID, okID = text(object, "id", uuidPattern)
	device, okDevice = text(object, "device_id", uuidPattern)
	order.Created, okCreated = instant(object, "created_at")
	order.Expires, okExpires = instant(object, "expires_at")
	params, okParams := object["params"].(map[string]any)
	if !okID || !okDevice || !okCreated || !okExpires || !okParams {
		return nil, Schema
	}
	if !parseParams(order, params) {
		return nil, Schema
	}
	// 4. the device and the expiry
	if device != deviceID {
		return nil, Schema
	}
	if !now.Before(order.Expires) {
		return nil, OrderExpired
	}
	return order, ""
}

func parseParams(order *Order, params map[string]any) bool {
	switch order.Kind {
	case "start":
		return parseStart(order, params)
	case "stop":
		vm, ok := text(params, "vm_id", vmPattern)
		order.VMID = vm
		return ok && exactKeys(params, []string{"vm_id"})
	}
	if vm, ok := text(params, "vm_id", vmPattern); ok && exactKeys(params, []string{"vm_id"}) {
		order.VMID = vm
		return true
	}
	if sha, ok := text(params, "image_sha256", shaPattern); ok && exactKeys(params, []string{"image_sha256"}) {
		order.ImageSHA256 = sha
		return true
	}
	return false
}

func parseStart(order *Order, params map[string]any) bool {
	if !exactKeys(params, startKeys) {
		return false
	}
	image, ok := params["image"].(map[string]any)
	if !ok || !(exactKeys(image, imageKeys) || exactKeys(image, addressKeys)) {
		return false
	}
	if _, named := image["address"]; named {
		address, isText := image["address"].(string)
		if !isText || !validAddress(address) {
			return false
		}
	}
	start := &Start{Network: "platform"}
	var okVM, okSHA, okSize, okCPUs, okMemory, okDisk, okBoot, okReserve bool
	var cpus, memory, disk, reserve int64
	var bootText string
	start.VMID, okVM = text(params, "vm_id", vmPattern)
	start.Image.SHA256, okSHA = text(image, "sha256", shaPattern)
	start.Image.Size, okSize = number(image, "size_bytes", 1, maxImageBytes)
	cpus, okCPUs = number(params, "cpus", 1, 16)
	memory, okMemory = number(params, "memory_mib", 1024, 1048576)
	disk, okDisk = number(params, "disk_gib", 1, 4096)
	reserve, okReserve = number(params, "reserve_gib", 1, 4096)
	bootText, okBoot = text(params, "boot", b64uPattern)
	if !okVM || !okSHA || !okSize || !okCPUs || !cpusAllowed[cpus] || !okMemory || !okDisk || !okBoot || !okReserve {
		return false
	}
	// the pattern and the length bound 1 to BootMax bytes of any kind; nothing is decoded
	if params["network"] != "platform" || len(bootText) < 2 || len(bootText) > 21846 {
		return false
	}
	start.Image.Address, _ = image["address"].(string)
	start.CPUs, start.MemoryMiB, start.DiskGiB, start.BootB64u = int(cpus), int(memory), int(disk), bootText
	start.ReserveGiB = int(reserve)
	order.Start = start
	return true
}

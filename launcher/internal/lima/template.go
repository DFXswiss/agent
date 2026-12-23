package lima

// The Lima template of one start (ADR-2020 section 3 point 1, L8): the instance is created from the image with exactly
// the order's values and nothing else of the host reaches it - Lima's plain mode (no mounts, no port forwards, no
// containerd, no guest agent), no SSH key of the host, no display. The boot data reach the VM unchanged as one file of
// its cloud-init provisioning (BootPath); the launcher writes the template for the one create call and removes it
// after, so it keeps the boot data in no file of its own (D-2020-9). Lima keeps the instance's own copy in the
// instance directory until the VM is deleted.

import (
	"encoding/json"
	"fmt"
	"runtime"
	"strings"
)

// BootPath is where the boot data land inside the VM (root-owned, 0600); the guest reads them there (ML-06).
const BootPath = "/var/lib/agent/boot"

// Networks are the YAML of the networks the installation may load (config.Networks).
var Networks = map[string]string{
	"user":  "networks: []\n",
	"vznat": "networks:\n- vzNAT: true\n",
}

// Spec is one start.
type Spec struct {
	VMID        string
	ImagePath   string
	ImageSHA256 string
	CPUs        int
	MemoryMiB   int
	DiskGiB     int
	Network     string
	Boot        []byte
}

func quote(text string) string {
	raw, _ := json.Marshal(text)
	return string(raw)
}

// limaArch is Lima's name of the host's architecture.
func limaArch() string {
	if runtime.GOARCH == "amd64" {
		return "x86_64"
	}
	return "aarch64"
}

// Template is the lima.yaml of a start.
func Template(spec Spec) ([]byte, error) {
	network, ok := Networks[spec.Network]
	if !ok {
		return nil, fmt.Errorf("lima: unknown network %q", spec.Network)
	}
	if spec.CPUs < 1 || spec.MemoryMiB < 1 || spec.DiskGiB < 1 || spec.ImagePath == "" || len(spec.ImageSHA256) != 64 {
		return nil, fmt.Errorf("lima: incomplete start")
	}
	var out strings.Builder
	fmt.Fprintf(&out, "# %s: written by the launcher for one start (ADR-2020 section 3)\n", spec.VMID)
	out.WriteString("vmType: vz\nos: Linux\nplain: true\n")
	fmt.Fprintf(&out, "images:\n- location: %s\n  arch: %s\n  digest: %s\n", quote(spec.ImagePath), quote(limaArch()),
		quote("sha256:"+spec.ImageSHA256))
	fmt.Fprintf(&out, "cpus: %d\nmemory: %s\ndisk: %s\n", spec.CPUs, quote(fmt.Sprintf("%dMiB", spec.MemoryMiB)),
		quote(fmt.Sprintf("%dGiB", spec.DiskGiB)))
	out.WriteString("mounts: []\n")
	out.WriteString("containerd:\n  system: false\n  user: false\n")
	out.WriteString("ssh:\n  loadDotSSHPubKeys: false\n  forwardAgent: false\n  forwardX11: false\n")
	out.WriteString("video:\n  display: \"none\"\n")
	out.WriteString(network)
	fmt.Fprintf(&out, "provision:\n- mode: data\n  path: %s\n  owner: \"root:root\"\n  permissions: \"600\"\n"+
		"  overwrite: true\n  content: %s\n", quote(BootPath), quote(string(spec.Boot)))
	return []byte(out.String()), nil
}

// DiskGiB reads the disk size the launcher wrote into an instance's lima.yaml ("" when it is not there).
func DiskGiB(limaYAML []byte) (int, bool) {
	for _, line := range strings.Split(string(limaYAML), "\n") {
		value, ok := strings.CutPrefix(line, "disk: ")
		if !ok {
			continue
		}
		var size int
		if _, err := fmt.Sscanf(strings.Trim(value, "\""), "%dGiB", &size); err == nil && size > 0 {
			return size, true
		}
	}
	return 0, false
}

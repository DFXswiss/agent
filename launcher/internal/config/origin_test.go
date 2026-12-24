package config

import (
	"encoding/json"
	"os"
	"path/filepath"
	"testing"
)

// testdata/origins.json holds the origins the runner's own agent_runner.sync.http.hub_origin gives, written by
// tests/platform/launcher/test_order_vectors.py, which compares the file with that function: Origin gives the same
// origin and host line for each of them - the default port left out, the host in lower case, an IPv6 address in
// brackets - and refuses each URL the runner refuses.
func TestOriginIsTheRunnersHubOrigin(t *testing.T) {
	raw, err := os.ReadFile(filepath.Join("testdata", "origins.json"))
	if err != nil {
		t.Fatal(err)
	}
	var vectors struct {
		Origins []struct {
			URL    string  `json:"url"`
			Origin *string `json:"origin"`
			Host   *string `json:"host"`
		} `json:"origins"`
	}
	if err := json.Unmarshal(raw, &vectors); err != nil {
		t.Fatal(err)
	}
	if len(vectors.Origins) == 0 {
		t.Fatal("no vectors")
	}
	for _, vector := range vectors.Origins {
		origin, host, err := Origin(vector.URL)
		switch {
		case vector.Origin == nil || vector.Host == nil:
			if err == nil {
				t.Errorf("%s: the runner refuses it, Origin gave %q %q", vector.URL, origin, host)
			}
		case err != nil:
			t.Errorf("%s: %v", vector.URL, err)
		case origin != *vector.Origin || host != *vector.Host:
			t.Errorf("%s: %q %q, the runner's %q %q", vector.URL, origin, host, *vector.Origin, *vector.Host)
		}
	}
}

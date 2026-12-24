package orders

// The strict JSON reading of an order and the canonical JSON the hub signs (04-crypto.md section 1,
// agent_hub.crypto.encoding.canonical): sorted keys, `,` and `:` without spaces, printable ASCII only, integers only.

import (
	"bytes"
	"crypto/ed25519"
	"encoding/base64"
	"encoding/json"
	"errors"
	"io"
	"sort"
	"strconv"
	"strings"
)

const maxSafe = 1<<53 - 1

// decodeStrict reads one JSON value: objects become map[string]any (a repeated key is refused), numbers json.Number,
// and nothing may follow the value.
func decodeStrict(data []byte) (any, error) {
	decoder := json.NewDecoder(bytes.NewReader(data))
	decoder.UseNumber()
	value, err := readValue(decoder, 0)
	if err != nil {
		return nil, err
	}
	if _, err := decoder.Token(); err != io.EOF {
		return nil, errors.New("data after the value")
	}
	return value, nil
}

func readValue(decoder *json.Decoder, depth int) (any, error) {
	if depth > 8 {
		return nil, errors.New("nested too deep")
	}
	token, err := decoder.Token()
	if err != nil {
		return nil, err
	}
	// at the start of a value the decoder yields only an opening delimiter, a string, a number, a bool or nil
	if token == json.Delim('{') {
		return readObject(decoder, depth)
	}
	if token == json.Delim('[') {
		return readList(decoder, depth)
	}
	return token, nil
}

func readObject(decoder *json.Decoder, depth int) (any, error) {
	object := map[string]any{}
	for decoder.More() {
		key, err := decoder.Token()
		if err != nil {
			return nil, err
		}
		name, _ := key.(string)
		if _, seen := object[name]; seen {
			return nil, errors.New("a key is repeated")
		}
		item, err := readValue(decoder, depth+1)
		if err != nil {
			return nil, err
		}
		object[name] = item
	}
	_, err := decoder.Token()
	return object, err
}

func readList(decoder *json.Decoder, depth int) (any, error) {
	list := []any{}
	for decoder.More() {
		item, err := readValue(decoder, depth+1)
		if err != nil {
			return nil, err
		}
		list = append(list, item)
	}
	_, err := decoder.Token()
	return list, err
}

func printable(text string) bool {
	for i := 0; i < len(text); i++ {
		if text[i] < 0x20 || text[i] > 0x7e {
			return false
		}
	}
	return true
}

// integer is the value of a JSON number that is an integer of the JavaScript safe range.
func integer(number json.Number) (int64, bool) {
	text := string(number)
	if strings.ContainsAny(text, ".eE") {
		return 0, false
	}
	value, err := strconv.ParseInt(text, 10, 64)
	if err != nil || value > maxSafe || value < -maxSafe {
		return 0, false
	}
	return value, true
}

// Sign is the order of raw (JSON without key_id and sig) signed as the hub signs it; for the tests of other packages
// and for the rehearsal's own hub double, never for an order of the hub.
func Sign(raw []byte, key ed25519.PrivateKey, keyID string) ([]byte, error) {
	value, err := decodeStrict(raw)
	if err != nil {
		return nil, err
	}
	object, ok := value.(map[string]any)
	if !ok {
		return nil, errors.New("an order is an object")
	}
	body, err := canonical(object)
	if err != nil {
		return nil, err
	}
	object["key_id"] = keyID
	object["sig"] = base64.RawURLEncoding.EncodeToString(ed25519.Sign(key, append([]byte(SignedPrefix), body...)))
	return json.Marshal(object)
}

// canonical writes a value of decodeStrict as canonical JSON.
func canonical(value any) ([]byte, error) {
	var out bytes.Buffer
	if err := writeCanonical(&out, value); err != nil {
		return nil, err
	}
	return out.Bytes(), nil
}

func writeString(out *bytes.Buffer, text string) error {
	if !printable(text) {
		return errors.New("a string outside printable ASCII")
	}
	out.WriteByte('"')
	for i := 0; i < len(text); i++ {
		if text[i] == '"' || text[i] == '\\' {
			out.WriteByte('\\')
		}
		out.WriteByte(text[i])
	}
	out.WriteByte('"')
	return nil
}

func writeCanonical(out *bytes.Buffer, value any) error {
	switch v := value.(type) {
	case nil:
		out.WriteString("null")
	case bool:
		out.WriteString(strconv.FormatBool(v))
	case string:
		return writeString(out, v)
	case json.Number:
		number, ok := integer(v)
		if !ok {
			return errors.New("a number that is no safe integer")
		}
		out.WriteString(strconv.FormatInt(number, 10))
	case []any:
		out.WriteByte('[')
		for index, item := range v {
			if index > 0 {
				out.WriteByte(',')
			}
			if err := writeCanonical(out, item); err != nil {
				return err
			}
		}
		out.WriteByte(']')
	case map[string]any:
		keys := make([]string, 0, len(v))
		for key := range v {
			keys = append(keys, key)
		}
		sort.Strings(keys)
		out.WriteByte('{')
		for index, key := range keys {
			if index > 0 {
				out.WriteByte(',')
			}
			if err := writeString(out, key); err != nil {
				return err
			}
			out.WriteByte(':')
			if err := writeCanonical(out, v[key]); err != nil {
				return err
			}
		}
		out.WriteByte('}')
	default:
		return errors.New("a value of no JSON type")
	}
	return nil
}

package probe

import (
	"bytes"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestOfflineDocumentUsesNativeNumbers(t *testing.T) {
	tmp := t.TempDir()
	m, d := filepath.Join(tmp, "conditions"), filepath.Join(tmp, "doc")
	write := func(name, value string) {
		if err := os.WriteFile(name, []byte(value), 0600); err != nil {
			t.Fatal(err)
		}
	}
	write(m, `[{"path":"$.value","equalsNumber":"42.50"}]`)
	var out bytes.Buffer
	run := func() error { out.Reset(); return Run([]string{"match", "document", m, d}, &out, io.Discard) }
	for _, c := range []struct{ doc, expected string }{
		{`{"value":42.5}`, `"match":true`},
		{`{"value":"42.5"}`, `"match":false`},
		{`{}`, `"match":false`},
	} {
		write(d, c.doc)
		if run() != nil || !strings.Contains(out.String(), c.expected) {
			t.Fatal(c, out.String())
		}
	}
	write(m, `[]`)
	if run() == nil {
		t.Fatal("empty predicate")
	}
}

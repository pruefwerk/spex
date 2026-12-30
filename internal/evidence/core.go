package evidence

import (
	"crypto/sha256"
	"fmt"
)

type object = map[string]any

func str(m object, key string) string { s, _ := m[key].(string); return s }
func hash(b []byte) string            { return fmt.Sprintf("%x", sha256.Sum256(b)) }

package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
)

// Invoke the demo's actual store and handler in memory. There is deliberately
// no token validation, delivery, offset, or transport observation here.
func project(in io.Reader, out io.Writer) error {
	var request struct {
		Payload string          `json:"payload"`
		Body    json.RawMessage `json:"body"`
	}
	if err := json.NewDecoder(in).Decode(&request); err != nil {
		return err
	}
	var event reading
	if err := json.Unmarshal([]byte(request.Payload), &event); err != nil {
		return err
	}
	state := &store{readings: map[string]reading{}}
	state.put(event)
	req := httptest.NewRequest(http.MethodPost, "/graphql", bytes.NewReader(request.Body))
	req.Header.Set("Authorization", "Bearer local")
	w := httptest.NewRecorder()
	projectionHandler(state, true).ServeHTTP(w, req)
	if w.Code != http.StatusOK {
		return fmt.Errorf("local handler status %d", w.Code)
	}
	_, err := io.Copy(out, w.Body)
	return err
}

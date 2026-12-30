package main

import (
	"bytes"
	"encoding/json"
	"testing"
)

func TestLocalStoreAndLookup(t *testing.T) {
	for _, key := range []string{"", "deviceId", "correlationId", "scenarioRunId"} {
		vars := map[string]any{"deviceId": "D", "correlationId": "C", "scenarioRunId": "R", "value": 42.5}
		event, _ := json.Marshal(vars)
		if key != "" {
			vars[key] = "other"
		}
		packet, _ := json.Marshal(map[string]any{"payload": string(event), "body": map[string]any{"variables": vars}})
		var buf bytes.Buffer
		if err := project(bytes.NewReader(packet), &buf); err != nil {
			t.Fatal(err)
		}
		var doc struct {
			Data struct{ LatestDeviceReading *reading }
		}
		if err := json.Unmarshal(buf.Bytes(), &doc); err != nil {
			t.Fatal(err)
		}
		got := doc.Data.LatestDeviceReading
		if (key == "") != (got != nil) || got != nil && got.Value.String() != "42.5" {
			t.Fatal(key, got)
		}
	}
}

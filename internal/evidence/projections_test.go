package evidence

import (
	"reflect"
	"testing"
)

func TestLocalPredicatesPreserveDeploymentClaims(t *testing.T) {
	p := Plan{Steps: []Step{
		{ID: "offset", Type: "redpanda.snapshotOffsets", Claim: "baseline"},
		{ID: "send", Type: "mqtt.publish", Claim: "publish"},
		{ID: "consume", Type: "redpanda.contains", Capability: "events", Claim: "fresh read"},
		{ID: "view", Type: "graphql.expect", Capability: "projection", Claim: "live query"},
		{ID: "unknown", Type: "foreign.opaque", Claim: "unmapped"},
	}}
	want := append([]Step(nil), p.Steps...)
	got := projections(p)
	if !reflect.DeepEqual(want, p.Steps) || len(got) != len(want) {
		t.Fatal("plan changed")
	}
	for i, k := range []string{"live", "live", "input", "component", "live"} {
		if got[i].Kind != k || got[i].Step != want[i].ID || got[i].Residual != want[i].Claim {
			t.Fatal(got[i])
		}
	}
	if got[2].Source != "send" || got[3].Source != "send" {
		t.Fatal("stimulus reference")
	}
	p.Steps = p.Steps[2:]
	for _, r := range projections(p) {
		if r.Kind != "live" {
			t.Fatal("missing source")
		}
	}
}
func TestUnknownPredicateRequiresDeployment(t *testing.T) {
	for _, s := range []Step{
		{Type: "http.requestJson", Capability: "workflow"},
		{Type: "http.requestJson", Capability: "decision", Evidence: object{"input": object{"path": "/v1/data/other"}}},
		{Type: "influxdb.expect", Evidence: object{"input": object{"match": []any{object{"path": "$.other"}}}}},
		{Type: "rabbitmq.expect"},
		{Type: "mongodb.expect", Evidence: object{"input": object{"filter": `{"tenant":"other"}`}}},
		{Type: "mongodb.expect", Evidence: object{"input": object{"filter": `{"correlationId":"ok"}`, "match": []any{object{"path": "$.time", "timeNotOlderThan": "2s"}}}}},
	} {
		if projections(Plan{Steps: []Step{s}})[0].Rule != "none" {
			t.Fatalf("unrecognized: %s", s.Type)
		}
	}
}

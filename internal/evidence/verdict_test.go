package evidence

import (
	"bytes"
	"encoding/json"
	"math"
	"testing"
)

func traceFixture(t *testing.T) (Plan, Receipt) {
	t.Helper()
	p := Plan{APIVersion: "spex.plan.v1", Environment: "kind", TargetHash: "fixture",
		RunID: "test-1", Scenario: "reading", BudgetMS: 60_000, Gates: []string{"identity", "isolation"}}
	r := Receipt{APIVersion: "spex.receipt.v1", Environment: p.Environment, RunID: p.RunID, Scenario: p.Scenario,
		Gates: []Gate{{"isolation", "fixture/namespace"}, {"identity", "fixture/context"}}}
	for i, op := range []string{"redpanda.snapshotOffsets", "mqtt.publish", "redpanda.contains", "graphql.expect"} {
		s := Step{ID: op, Type: op, Capability: "telemetry", Claim: op, InputHash: "input-" + op,
			Evidence: map[string]any{"expected": 42.5, "coordinates": struct{ Z, A int }{3, 5}}}
		start, end := []int64{0, 100000, 110000, 139000}[i], []int64{100000, 105000, 138000, 160000}[i]
		provider := []string{"redpanda", "mqtt", "redpanda", "graphql"}[i]
		s.Evidence["provider"], s.Evidence["input"] = provider, object{}
		o := Observation{ID: s.ID, Type: op, InputHash: s.InputHash, Status: "passed", Ref: "fixture/" + op, StartMS: &start, EndMS: &end,
			Envelope: Envelope{OperationID: s.ID, OperationType: op, Provider: provider, Status: "passed", Result: object{}}}
		if i == 0 {
			s.Evidence["input"] = object{"runId": p.RunID, "topics": []any{"events"}}
			o.Snapshot = &Snapshot{APIVersion: "spex.offsets.v0.1", RunID: p.RunID, Topics: map[string]object{"events": {"0": 42}}}
		}
		if i == 2 {
			s.Evidence["input"] = object{"runId": p.RunID, "topic": "events", "match": []any{object{"path": "$.scenarioRunId", "equalsString": p.RunID}, object{"path": "$.value", "equalsNumber": "42.5"}}}
			o.Envelope.Result["matchedMessage"] = object{"topic": "events", "partition": 0, "offset": 42, "value": `{"scenarioRunId":"test-1","value":42.50}`}
		}
		p.Steps = append(p.Steps, s)
		r.Steps = append(r.Steps, o)
	}
	var err error
	p.Digest, err = PlanDigest(p)
	if err != nil {
		t.Fatal(err)
	}
	r.Digest = p.Digest
	return p, r
}

func TestTraceValidation(t *testing.T) {
	// The first 100s belong to the snapshot. The remaining 60s include gaps.
	for name, modify := range map[string]func(*Plan, *Receipt){
		"missing envelope":         func(_ *Plan, r *Receipt) { r.Steps[1].Envelope = Envelope{} },
		"wrong provider":           func(_ *Plan, r *Receipt) { r.Steps[1].Envelope.Provider = "custom" },
		"wrong envelope ID":        func(_ *Plan, r *Receipt) { r.Steps[1].Envelope.OperationID = "other" },
		"wrong envelope operation": func(_ *Plan, r *Receipt) { r.Steps[1].Envelope.OperationType = "other" },
		"wrong status":             func(_ *Plan, r *Receipt) { r.Steps[1].Envelope.Status = "failed" },
		"unconfirmed mismatch":     func(_ *Plan, r *Receipt) { r.Steps[1].Status = "mismatch" },
		"no snapshot":              func(_ *Plan, r *Receipt) { r.Steps[0].Snapshot = nil },
		"old snapshot":             func(_ *Plan, r *Receipt) { r.Steps[0].Snapshot.RunID = "old" },
		"unknown partition":        func(_ *Plan, r *Receipt) { r.Steps[0].Snapshot.Topics["events"] = object{"1": 42} },
		"negative offset":          func(_ *Plan, r *Receipt) { r.Steps[0].Snapshot.Topics["events"]["0"] = -1 },
		"old record":               func(_ *Plan, r *Receipt) { r.Steps[0].Snapshot.Topics["events"]["0"] = 43 },
		"foreign topic": func(_ *Plan, r *Receipt) {
			r.Steps[2].Envelope.Result["matchedMessage"].(object)["topic"] = "elsewhere"
		},
		"wrong value": func(_ *Plan, r *Receipt) {
			r.Steps[2].Envelope.Result["matchedMessage"].(object)["value"] = `{"scenarioRunId":"test-1","value":"42.5"}`
		},
		"wrong run in message": func(_ *Plan, r *Receipt) {
			r.Steps[2].Envelope.Result["matchedMessage"].(object)["value"] = `{"scenarioRunId":"old","value":42.5}`
		},
		"wrong target":           func(_ *Plan, r *Receipt) { r.Environment = "aws" },
		"wrong run":              func(_ *Plan, r *Receipt) { r.RunID = "test-2" },
		"wrong scenario":         func(_ *Plan, r *Receipt) { r.Scenario += "-other" },
		"wrong version":          func(_ *Plan, r *Receipt) { r.APIVersion += "beta" },
		"wrong digest":           func(_ *Plan, r *Receipt) { r.Digest = "" },
		"contract drift":         func(p *Plan, _ *Receipt) { p.TargetHash = "changed" },
		"evidence drift":         func(p *Plan, _ *Receipt) { p.Steps[1].Evidence["expected"] = 42.6 },
		"invalid number":         func(p *Plan, _ *Receipt) { p.Steps[1].Evidence["expected"] = math.NaN() },
		"declared only":          func(_ *Plan, r *Receipt) { r.Gates = nil },
		"duplicate gate":         func(_ *Plan, r *Receipt) { r.Gates[1] = r.Gates[0] },
		"wrong gate":             func(_ *Plan, r *Receipt) { r.Gates[0].ID = "extra" },
		"missing gate evidence":  func(_ *Plan, r *Receipt) { r.Gates[0].Ref = "   " },
		"partial":                func(_ *Plan, r *Receipt) { r.Steps = r.Steps[:3] },
		"duplicate":              func(_ *Plan, r *Receipt) { r.Steps[2] = r.Steps[1] },
		"reordered":              func(_ *Plan, r *Receipt) { r.Steps[0], r.Steps[1] = r.Steps[1], r.Steps[0] },
		"wrong input":            func(_ *Plan, r *Receipt) { r.Steps[1].InputHash = "other" },
		"wrong operation":        func(_ *Plan, r *Receipt) { r.Steps[2].Type = "redpanda.ping" },
		"missing probe evidence": func(_ *Plan, r *Receipt) { r.Steps[2].Ref = "" },
		"runner failure":         func(_ *Plan, r *Receipt) { r.Steps[1].Status = "failed" },
		"missing time":           func(_ *Plan, r *Receipt) { r.Steps[3].EndMS = nil },
		"negative time":          func(_ *Plan, r *Receipt) { *r.Steps[0].StartMS = -1 },
		"overlap":                func(_ *Plan, r *Receipt) { *r.Steps[2].StartMS = 104999 },
		"backwards":              func(_ *Plan, r *Receipt) { *r.Steps[3].EndMS = 138999 },
		"unavailable after mismatch": func(_ *Plan, r *Receipt) {
			r.Steps[1].Envelope.Status = "failed"
			r.Steps[1].Status, r.Steps[2].Status = "mismatch", "unavailable"
		},
	} {
		t.Run(name, func(t *testing.T) {
			p, r := traceFixture(t)
			modify(&p, &r)
			if v := Evaluate(p, r); v.Status != "inconclusive" {
				t.Fatal(v)
			}
		})
	}
}

func TestNoEmptySuccess(t *testing.T) {
	for _, modify := range []func(*Plan, *Receipt){
		func(p *Plan, r *Receipt) { p.Gates, r.Gates = nil, nil },
		func(p *Plan, r *Receipt) { p.Steps, r.Steps = nil, nil },
		func(p *Plan, r *Receipt) { p.Steps, r.Steps = p.Steps[:1], r.Steps[:1] },
		func(p *Plan, r *Receipt) { p.BudgetMS = -1 },
		func(p *Plan, r *Receipt) { p.Steps[2].ID, r.Steps[2].ID = p.Steps[1].ID, p.Steps[1].ID },
	} {
		p, r := traceFixture(t)
		modify(&p, &r)
		p.Digest, _ = PlanDigest(p)
		r.Digest = p.Digest
		if v := Evaluate(p, r); v.Status != "inconclusive" {
			t.Fatal(v)
		}
	}
}

func TestTraceVerdict(t *testing.T) {
	p, r := traceFixture(t)
	var decoded Plan
	data, err := json.MarshalIndent(p, "", "  ")
	if err != nil {
		t.Fatal(err)
	}
	decoder := json.NewDecoder(bytes.NewReader(data))
	decoder.UseNumber()
	if err := decoder.Decode(&decoded); err != nil {
		t.Fatal(err)
	}
	if v := Evaluate(decoded, r); v.Status != "passed" {
		t.Fatal(v)
	}
	*r.Steps[3].EndMS++
	if v := Evaluate(p, r); v.Status != "failed" || v.Reason != "observation budget exceeded" {
		t.Fatal(v)
	}
	p.BudgetMS = 0
	p.Digest, _ = PlanDigest(p)
	r.Digest = p.Digest
	if v := Evaluate(p, r); v.Status != "passed" {
		t.Fatal(v)
	}
	r.Steps[3].Status = "mismatch"
	r.Steps[3].Envelope.Status = "failed"
	if v := Evaluate(p, r); v.Status != "failed" || v.Reason != "explicit mismatch at graphql.expect" {
		t.Fatal(v)
	}
}

func TestNativeEvidence(t *testing.T) {
	check := func(op string, input, good object, bad ...object) {
		t.Helper()
		s := Step{Type: op, Evidence: object{"input": input}}
		if !supports(s, good, nil, nil, "test") {
			t.Errorf("%s refused valid result", op)
		}
		for _, out := range bad {
			if supports(s, out, nil, nil, "test") {
				t.Errorf("%s accepted %v", op, out)
			}
		}
	}
	check("redis.assertValueEquals", object{"key": "k", "equals": "active"}, object{"key": "k", "value": "active"}, object{"key": "k", "value": "inactive"}, object{"key": "other", "value": "active"})
	check("influxdb.expect", object{}, object{"rowCount": json.Number("1")}, object{"rowCount": 0}, object{"rowCount": "1"}, object{})
	fields := func(path string, value any) object {
		return object{"expectedStatus": json.Number("200"), "expectedFields": object{path: value}}
	}
	body := func(value string) object { return object{"statusCode": 200, "body": value} }
	check("http.requestJson", fields("/result", false), body(`{"result":false}`), body(`{}`), body(`{"result":0}`), body(`{"result":true}`), object{"statusCode": 404, "body": `{"result":false}`})
	check("http.requestJson", fields("/workflowExecutionInfo/execution/runId", "test"), body(`{"workflowExecutionInfo":{"execution":{"runId":"test"}}}`), body(`{"workflowExecutionInfo":{"execution":{"runId":"old"}}}`))
	result := object{"matchedMessage": object{"topic": "events", "offset": 0, "partition": 0, "value": `{"correlationId":"seed"}`}}
	check("redpanda.contains", object{"fromBeginning": true, "topic": "events", "runId": "test", "match": []any{object{"path": "$.correlationId", "equalsString": "seed"}}}, result, object{})
}

package evidence

import "encoding/json"

// A projection is a separately testable predicate, never a partial live receipt.
// Each entry identifies the premise being assumed and the residual observation.
type projection struct {
	Step     string `json:"step"`
	Kind     string `json:"kind"`
	Rule     string `json:"rule"`
	Source   string `json:"source,omitempty"`
	Premise  string `json:"premise"`
	Residual string `json:"residual"`
}

func projections(p Plan) []projection {
	var out []projection
	var mqtt, rabbit string
	for _, s := range p.Steps {
		r := projection{Step: s.ID, Kind: "live", Rule: "none", Premise: "No independent local predicate", Residual: s.Claim}
		x := child(s.Evidence, "input")
		switch s.Type {
		case "mqtt.publish":
			mqtt = s.ID
		case "rabbitmq.publish":
			rabbit = s.ID
		case "redpanda.contains":
			if s.Capability == "archive" {
				r.Kind, r.Rule, r.Premise = "input", "seed-event", "Fixture writes the specified seed"
			} else if s.Capability == "events" && mqtt != "" {
				r.Kind, r.Rule, r.Source, r.Premise = "input", "published-event", mqtt, "Ingestor forwards the payload bytes"
			}
		case "graphql.expect":
			if s.Capability == "projection" && mqtt != "" {
				r.Kind, r.Rule, r.Source, r.Premise = "component", "project-reading", mqtt, "One supplied event enters the demo store"
			}
		case "mongodb.expect":
			var filter object
			if json.Unmarshal([]byte(str(x, "filter")), &filter) == nil && len(filter) == 1 && str(filter, "correlationId") != "" {
				r.Kind, r.Rule, r.Premise = "input", "seed-document", "A document has the independent retained identity"
			}
		case "redis.assertValueEquals":
			r.Kind, r.Rule, r.Premise = "input", "seed-value", "The seeded key retains its initial bytes"
		case "postgresql.expect":
			r.Kind, r.Rule, r.Premise = "component", "standalone-query", "Fresh single-row fixture, identical SQL, argument and SELECT role"
		case "influxdb.expect":
			m := entries(x, "match")
			if len(m) == 1 && stringMatch(x, "$.rows[0].correlationId") != "" {
				r.Kind, r.Rule, r.Premise = "input", "point-tag", "Flux selects the seeded point and preserves its correlation tag"
			}
		case "rabbitmq.expect":
			if rabbit != "" {
				r.Kind, r.Rule, r.Source, r.Premise = "input", "published-message", rabbit, "The broker delivers the submitted message unchanged"
			}
		case "http.requestJson":
			if s.Capability == "decision" && x["path"] == "/v1/data/purchasing/allow" && len(child(x, "expectedFields")) == 1 {
				r.Kind, r.Rule, r.Premise = "component", "rego-boolean", "Same policy bytes, input, data and deterministic built-ins"
			}
		}
		// A freshness assertion changes with the observer's clock.
		for _, raw := range entries(x, "match") {
			if m, ok := raw.(object); !ok || m["timeNotOlderThan"] != nil {
				r.Kind, r.Rule, r.Source, r.Premise = "live", "none", "", "Requires an observation clock"
			}
		}
		out = append(out, r)
	}
	return out
}

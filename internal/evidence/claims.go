package evidence

import (
	"encoding/json"
	"fmt"
	"net/url"
	"strings"

	w "github.com/pruefwerk/spex/internal/workspace"
)

// On this telemetry path the request device is also an output invariant.
// Preserve independently authored value oracles. Reject conflicting identities.
func Strengthen(in w.Inputs) error {
	sent := map[string]object{}
	for i, op := range w.NormalizeLegacyOperations(in) {
		native := &in.Scenario.Spec.Operations[i]
		switch op.Type {
		case "mqtt.publish", "rabbitmq.publish":
			var body object
			if json.Unmarshal([]byte(str(op.With, "payload")), &body) != nil || body["scenarioRunId"] != in.RunID || body["correlationId"] != op.With["correlationId"] {
				return fmt.Errorf("unscoped stimulus %s", op.ID)
			}
			sent[op.ID] = body
			if native.RabbitMQ != nil && !strings.Contains(native.RabbitMQ.RoutingKey, "${scenarioRunId}") {
				return fmt.Errorf("shared routing key")
			}
		case "graphql.expect", "redpanda.contains", "rabbitmq.expect":
			if native.Redpanda == nil && native.GraphQL == nil && native.RabbitMQ == nil {
				return fmt.Errorf("missing native assertion")
			}
			if native.Redpanda != nil && native.Redpanda.FromBeginning {
				if native.Redpanda.ScenarioScoped == nil || *native.Redpanda.ScenarioScoped || native.After != "" {
					return fmt.Errorf("history cannot prove new delivery")
				}
				continue
			}
			body := sent[native.After]
			if body == nil {
				return fmt.Errorf("missing earlier stimulus for %s", op.ID)
			}
			corr := op.With["correlationId"]
			var list *[]w.Matcher
			path := "$.deviceId"
			if q := native.GraphQL; q != nil {
				vars, _ := op.With["variables"].(object)
				corr = vars["correlationId"]
				if vars["deviceId"] != body["deviceId"] {
					return fmt.Errorf("query device differs from published device")
				}
				list = &q.Match
				path = "$.data.latestDeviceReading.deviceId"
			} else if r := native.Redpanda; r != nil {
				list = &r.Match
			}
			if corr != body["correlationId"] {
				return fmt.Errorf("broken correlation in %s", op.ID)
			}
			if list == nil {
				if native.RabbitMQ == nil || !strings.Contains(native.RabbitMQ.Queue, "${scenarioRunId}") {
					return fmt.Errorf("shared delivery queue")
				}
				continue
			}
			id := str(body, "deviceId")
			if id == "" {
				return fmt.Errorf("missing stimulus device")
			}
			found := false
			value := false
			for _, m := range *list {
				if m.Path == strings.TrimSuffix(path, "deviceId")+"value" && m.EqualsNumber != "" {
					value = true
				}
				if m.Path == path {
					if found || m.EqualsString != id {
						return fmt.Errorf("ambiguous device assertion")
					}
					found = true
				}
			}
			if !value {
				return fmt.Errorf("missing numeric reading expectation")
			}
			if !found {
				*list = append(*list, w.Matcher{Path: path, EqualsString: id})
			}
		}
	}
	return nil
}

func stringMatch(m object, path string) string {
	for _, e := range entries(m, "match") {
		x, _ := e.(object)
		if x["path"] == path {
			return str(x, "equalsString")
		}
	}
	return ""
}
func matches(m object, path string, expected string) bool {
	return expected != "" && stringMatch(m, path) == expected
}

// A rule names the most specific supported claim and the independent evidence
// required of the environment. Unrecognised semantics fail closed.
func classify(p *Plan, op w.LoweredOperation) (string, string, string, error) {
	x, b := op.With, op.Binding.With
	corr := str(x, "correlationId")
	switch op.OperationType {
	case "mqtt.publish":
		return "ingress", "Publish request completed for the rendered telemetry payload", "publish bridge-ready", nil
	case "redpanda.snapshotOffsets":
		return "events", "Record partition baselines for this run before publication", "snapshot retain-offsets", nil
	case "redpanda.contains":
		if !matches(x, "$.correlationId", corr) {
			break
		}
		if x["fromBeginning"] == true {
			return "archive", "Find a retained event with the specified seed", "read retained-seed", nil
		}
		if len(p.Steps) < 2 || p.Steps[0].Type != "redpanda.snapshotOffsets" || !matches(x, "$.scenarioRunId", p.RunID) {
			break
		}
		return "events", "Find a matching event at or beyond this run's partition baseline", "read snapshot retain-offsets", nil
	case "graphql.expect":
		v, _ := x["variables"].(object)
		auth, _ := b["auth"].(object)
		if auth["type"] != "keycloakClientCredentials" || !matches(x, "$.data.latestDeviceReading.scenarioRunId", p.RunID) || !matches(x, "$.data.latestDeviceReading.correlationId", str(v, "correlationId")) {
			break
		}
		return "projection", "Observe the expected reading and returned device through the API", "query client-credentials device-lookup", nil
	case "mongodb.expect":
		if x["scenarioScoped"] == false && matches(x, "$.correlationId", corr) {
			return "documents", "Find a document for the same retained seed", "read seeded-document", nil
		}
	case "custom.echo":
		return "echo", "Invoke the registered echo operation successfully (no output equality claim)", "invoke custom-image", nil
	case "redis.assertValueEquals":
		if (strings.HasPrefix(str(b, "uri"), "redis://") || strings.HasPrefix(str(b, "uri"), "rediss://")) && str(x, "key") != "" && str(x, "equals") != "" {
			return "cache", "Read the expected value at this key", "get seeded-key", nil
		}
	case "postgresql.expect":
		args, _ := x["args"].([]any)
		if len(args) == 1 && args[0] == corr && matches(x, "$.scenario_run_id", p.RunID) && matches(x, "$.id", corr) {
			return "users", "Exactly one row returned by the query matches this user and run", "read-only isolated-row-for-run", nil
		}
	case "influxdb.expect":
		conditions, _ := x["match"].([]any)
		if b["version"] == "v2" && x["language"] == "flux" && str(b, "org") != "" && str(b, "endpoint") != "" && str(x, "query") != "" && len(conditions) > 0 && stringMatch(x, "$.rows[0].correlationId") != "" {
			return "series", "Observe the expected field in the Flux query result", "flux recent-fixture", nil
		}
	case "rabbitmq.publish":
		return "queue", "Submit the correlated message to the configured exchange and route", "publish route-installed dedicated-queue-per-run", nil
	case "rabbitmq.expect":
		if matches(x, "$.scenarioRunId", p.RunID) && matches(x, "$.correlationId", corr) {
			return "queue", "Consume the matching delivery on the isolated queue", "consume-ack dedicated-queue-per-run route-installed", nil
		}
	case "http.requestJson":
		fields, _ := x["expectedFields"].(object)
		if natural(x["expectedStatus"]) != 200 {
			break
		}
		u, err := url.ParseRequestURI(str(x, "path"))
		if err != nil {
			break
		}
		if x["method"] == "GET" {
			const base = "/workflowExecutionInfo/"
			wf, run := str(fields, base+"execution/workflowId"), str(fields, base+"execution/runId")
			parts := strings.Split(u.Path, "/")
			if len(parts) == 7 && strings.HasPrefix(u.Path, "/api/v1/namespaces/") && parts[4] != "" && parts[5] == "workflows" && parts[6] == wf && wf != "" && run != "" && u.RawQuery == "execution.runId="+run && fields[base+"status"] == "WORKFLOW_EXECUTION_STATUS_COMPLETED" {
				return "workflow", "Observe completion of the named workflow and exact execution", "describe-exact-run http-result-capture", nil
			}
		}
		if _, ok := fields["/result"].(bool); ok && x["method"] == "POST" && strings.HasPrefix(u.Path, "/v1/data/") && x["retryWrites"] == false && json.Valid([]byte(str(x, "body"))) && len(u.Path) > len("/v1/data/") {
			return "decision", "Observe an explicit Boolean decision for this input and policy", "policy-revision http-result-capture", nil
		}
	}
	return "", "", "", fmt.Errorf("%s: unsupported or insufficiently scoped %s", op.OperationID, op.OperationType)
}

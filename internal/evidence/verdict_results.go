package evidence

import (
	"encoding/json"
	"math/big"
	"strconv"
	"strings"
)

type Envelope struct {
	OperationID   string   `json:"operationId"`
	OperationType string   `json:"operationType"`
	Provider      string   `json:"provider"`
	Status        string   `json:"status"`
	Result        object   `json:"result"`
	Evidence      []object `json:"evidence"`
	Diagnostics   []object `json:"diagnostics"`
}

type Snapshot struct {
	APIVersion string            `json:"apiVersion"`
	RunID      string            `json:"scenarioRunId"`
	CreatedAt  string            `json:"createdAt,omitempty"`
	Topics     map[string]object `json:"topics"`
}

// Require integral JSON numbers. Strings, null, missing fields and overflow are invalid.
func natural(v any) int64 {
	b, err := json.Marshal(v)
	if err == nil {
		if n, err := strconv.ParseInt(string(b), 10, 64); err == nil && n >= 0 {
			return n
		}
	}
	return -1
}

func supports(s Step, result object, snapshot, base *Snapshot, run string) bool {
	in, ok := s.Evidence["input"].(object)
	if !ok {
		return false
	}
	switch s.Type {
	case "redis.assertValueEquals":
		return str(in, "key") != "" && str(in, "equals") != "" && str(result, "key") == in["key"] && str(result, "value") == in["equals"]
	case "influxdb.expect":
		return natural(result["rowCount"]) > 0
	case "http.requestJson":
		fields, _ := in["expectedFields"].(object)
		var doc any
		if natural(result["statusCode"]) < 100 || natural(result["statusCode"]) != natural(in["expectedStatus"]) || len(fields) == 0 || json.Unmarshal([]byte(str(result, "body")), &doc) != nil {
			return false
		}
		for pointer, want := range fields {
			if !strings.HasPrefix(pointer, "/") {
				return false
			}
			got := doc
			for _, k := range strings.Split(pointer[1:], "/") {
				m, _ := got.(object)
				got = m[k]
			}
			switch want.(type) {
			case bool, string:
				if got != want {
					return false
				}
			default:
				return false
			}
		}
		return true
	case "redpanda.snapshotOffsets":
		topics, _ := in["topics"].([]any)
		if snapshot == nil || snapshot.APIVersion != "spex.offsets.v0.1" || snapshot.RunID != run || in["runId"] != run || len(topics) == 0 || len(snapshot.Topics) != len(topics) {
			return false
		}
		for _, item := range topics {
			topic, _ := item.(string)
			if topic == "" || len(snapshot.Topics[topic]) == 0 {
				return false
			}
			for partition, offset := range snapshot.Topics[topic] {
				n, err := strconv.ParseUint(partition, 10, 31)
				if err != nil || strconv.FormatUint(n, 10) != partition || natural(offset) < 0 {
					return false
				}
			}
		}
		return true
	case "redpanda.contains":
		msg, _ := result["matchedMessage"].(object)
		topic, partition, offset := str(msg, "topic"), natural(msg["partition"]), natural(msg["offset"])
		if topic == "" || topic != in["topic"] || partition < 0 || partition > 2147483647 || offset < 0 || in["runId"] != run {
			return false
		}
		if in["fromBeginning"] != true {
			if base == nil {
				return false
			}
			min := natural(base.Topics[topic][strconv.FormatInt(partition, 10)])
			if min < 0 || offset < min {
				return false
			}
		}
		list, _ := in["match"].([]any)
		return streamMatch(str(msg, "value"), list)
	case "mqtt.publish", "graphql.expect", "mongodb.expect", "postgresql.expect", "rabbitmq.publish", "rabbitmq.expect", "custom.echo":
		return true // Rely on the native probe and collector for these operations.
	}
	return false
}

// Only the stream predicates of this portfolio are supported. Refuse other shapes.
func streamMatch(raw string, list []any) bool {
	var doc object
	d := json.NewDecoder(strings.NewReader(raw))
	d.UseNumber()
	if len(list) == 0 || !json.Valid([]byte(raw)) || d.Decode(&doc) != nil {
		return false
	}
	for _, item := range list {
		m, _ := item.(object)
		path := str(m, "path")
		if len(m) != 2 || !strings.HasPrefix(path, "$.") || strings.ContainsAny(path[2:], ".[]") {
			return false
		}
		got := doc[path[2:]]
		if want, ok := m["equalsString"].(string); ok {
			if got != want {
				return false
			}
		} else {
			n, ok := got.(json.Number)
			if !ok {
				return false
			}
			a, ok1 := new(big.Rat).SetString(string(n))
			b, ok2 := new(big.Rat).SetString(str(m, "equalsNumber"))
			if !ok1 || !ok2 || a.Cmp(b) != 0 {
				return false
			}
		}
	}
	return true
}

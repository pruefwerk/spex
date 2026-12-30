package evidence

import (
	"fmt"
	"path/filepath"
	"regexp"
	"strings"
)

// Seed facts belong to the test setup. Do not populate them from the result oracle.
// These are public disposable data. No credentials enter the compiler.
type seeds struct {
	CacheValue string `json:"cacheValue,omitempty"`
	User       string `json:"user,omitempty"`
	RetainedID string `json:"retainedId,omitempty"`
	Workflow   string `json:"workflow,omitempty"`
	Series     *struct {
		Bucket      string   `json:"bucket"`
		Measurement string   `json:"measurement"`
		ID          string   `json:"id"`
		Value       *float64 `json:"value"`
	} `json:"series,omitempty"`
}

type requests = map[string]object
type provisionPlan struct {
	Version  string            `json:"apiVersion"`
	Requests requests          `json:"requests"`
	Plans    map[string]string `json:"plans"`
}

var fixtureName = regexp.MustCompile(`^[a-zA-Z0-9][a-zA-Z0-9._:-]{0,127}$`)

func addRequest(out requests, role string, args object) error {
	for k, v := range args {
		if text, ok := v.(string); ok && (!fixtureName.MatchString(text) || role != "cache" && strings.Contains(text, ":")) {
			return fmt.Errorf("invalid %s field %s", role, k)
		}
	}
	if old, ok := out[role]; ok && !equalJSON(old, args) {
		return fmt.Errorf("conflicting %s fixtures require separate isolation", role)
	}
	out[role] = args
	return nil
}

// Requests are inferred from revalidated native operations. Restrict setup to
// supported disposable service shapes. Never execute arbitrary SQL or Flux here.
func provision(p Plan, in seeds) (requests, seeds, error) {
	out := requests{}
	var scope seeds
	fail := func(role string) (requests, seeds, error) {
		return nil, scope, fmt.Errorf("missing or unsupported %s fixture facts", role)
	}
	var route, exchange string
	for _, s := range p.Steps {
		role := s.Capability
		x := child(s.Evidence, "input")
		args := object{}
		switch role {
		case "events":
			if s.Type == "redpanda.snapshotOffsets" {
				continue
			}
			args["topic"] = str(x, "topic")
		case "ingress", "projection", "echo":
		case "cache":
			scope.CacheValue = in.CacheValue
			args = object{"key": str(x, "key"), "value": in.CacheValue}
		case "users":
			if str(x, "query") != "select scenario_run_id, id from users where id = $1" {
				return fail(role)
			}
			scope.User = in.User
			args = object{"id": in.User, "run": p.RunID}
		case "queue":
			if s.Type == "rabbitmq.publish" {
				route, exchange = str(x, "routingKey"), str(x, "exchange")
				continue
			}
			args = object{"route": route, "exchange": exchange, "queue": str(x, "queue")}
		case "archive", "documents":
			scope.RetainedID = in.RetainedID
			args["id"] = in.RetainedID
			if role == "archive" {
				args["topic"] = str(x, "topic")
			} else {
				args["collection"] = str(x, "collection")
			}
		case "workflow":
			scope.Workflow = in.Workflow
			if !strings.HasPrefix(str(x, "path"), "/api/v1/namespaces/default/workflows/"+in.Workflow+"?") {
				return fail(role)
			}
			args["id"] = in.Workflow
		case "series":
			if in.Series == nil || in.Series.Value == nil || !strings.HasPrefix(str(x, "query"), "from(bucket: \""+in.Series.Bucket+"\")") {
				return fail(role)
			}
			scope.Series = in.Series
			args = object{"measurement": in.Series.Measurement, "bucket": in.Series.Bucket, "id": in.Series.ID, "value": *in.Series.Value}
		case "decision":
			for _, g := range p.Gates {
				if v, ok := strings.CutPrefix(g, "loaded-policy-source/"); ok {
					args["sha256"] = v
				}
			}
			if len(args) != 1 {
				return fail(role)
			}
		default:
			return fail(role)
		}
		if err := addRequest(out, role, args); err != nil {
			return nil, scope, err
		}
	}
	if len(out) == 0 {
		return fail("empty")
	}
	return out, scope, nil
}

// CompileFixtures runs inside the existing staging directory. A conflict
// aborts the entire compilation before any provider is invoked.
func CompileFixtures(root string, dirs []string, input string) error {
	var facts seeds
	if err := rawFile(input, &facts); err != nil {
		return err
	}
	suite := provisionPlan{"spex.provision.v1", requests{}, map[string]string{}}
	for _, dir := range dirs {
		w, err := loadWork(filepath.Join(dir, "obligations.json"))
		if err != nil {
			return err
		}
		if w.index.Spec.Context != "kind-kind" {
			return fmt.Errorf("local fixtures require kind-kind")
		}
		r, scope, err := provision(w.plan, facts)
		if err != nil {
			return fmt.Errorf("%s: %w", w.plan.Scenario, err)
		}
		for role, args := range r {
			if err := addRequest(suite.Requests, role, args); err != nil {
				return err
			}
		}
		suite.Plans[filepath.Base(dir)] = w.plan.Digest
		// Informational only. The live verifier still derives every mandatory gate.
		local := object{"apiVersion": "spex.projections.v1", "plan": w.plan.Digest, "steps": projections(w.plan)}
		if err := retain(dir, "projections.json", local); err != nil {
			return err
		}
		var q qualification
		if err := rawFile(filepath.Join(dir, "qualification.json"), &q); err != nil {
			return err
		}
		q.Setup = &scope
		if err := retain(dir, "qualification.json", q); err != nil {
			return err
		}
	}
	if len(dirs) == 0 || len(suite.Plans) != len(dirs) {
		return fmt.Errorf("missing or duplicate fixture plans")
	}
	return retain(root, "provision.json", suite)
}

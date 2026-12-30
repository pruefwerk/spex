package evidence

import (
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	w "github.com/pruefwerk/spex/internal/workspace"
)

func TestNoUserSelectedRequirements(t *testing.T) {
	for name, change := range map[string]func(*Plan){
		"dropped gate":      func(p *Plan) { p.Gates = slices.DeleteFunc(p.Gates, func(s string) bool { return s == "cache/get" }) },
		"weakened step":     func(p *Plan) { p.Steps[1].Requires = []string{"get"} },
		"claim":             func(p *Plan) { p.Steps[0].Claim = "HTTP responded" },
		"target":            func(p *Plan) { p.TargetHash = hash([]byte("replacement")) },
		"late allowance":    func(p *Plan) { p.BudgetMS = 60000 },
		"weakened ordering": func(p *Plan) { p.Steps[1].Evidence["dependsOn"] = []string{"any"} },
		"changed role":      func(p *Plan) { p.Steps[1].Capability = "cache2" },
	} {
		t.Run(name, func(t *testing.T) {
			s := collectorRun(t)
			p := s.plan
			change(&p)
			var err error
			if p.Digest, err = PlanDigest(p); err != nil {
				t.Fatal(err)
			}
			if err = retain(s.base, "obligations.json", p); err != nil {
				t.Fatal(err)
			}
			if _, err = loadWork(s.path); err == nil || !strings.Contains(err.Error(), "mandatory native obligations") {
				t.Fatalf("expected derivation refusal, got %v", err)
			}
		})
	}
}
func TestNativeTargetObligations(t *testing.T) {
	for _, item := range []struct{ ctx, ns, want string }{
		{"kind-demo", "spex-test", "kind"}, {"eks-dev", "qa", "aws"}, {"fake", "spex-test", ""}, {"kind-demo", "default", ""}, {"kind-", "spex-test", ""}, {"eks-prod", "default", ""},
	} {
		env, gates, err := target(item.ctx, item.ns)
		if env != item.want || (err == nil) != (item.want != "") {
			t.Errorf("misclassified %s/%s", item.ctx, item.ns)
		}
		if env != "" && (!slices.Contains(gates, "monotonic-run-timeline") || !slices.Contains(gates, "context/"+item.ctx)) {
			t.Error("missing target gate")
		}
	}
}
func TestSuiteFacts(t *testing.T) {
	var suite w.ResolvedScenarioSuite
	root := t.TempDir()
	suite.Path = filepath.Join(root, "suite.yaml")
	suite.Suite.APIVersion = w.QualifiedSuite
	spec := &suite.Suite.Spec
	for _, d := range []string{"0s", "-5s", "4.1ms", "inf", "60", "9223372036854775808s"} {
		spec.DeliveryBudget = d
		if _, err := Prepare(suite); err == nil {
			t.Errorf("accepted %q", d)
		}
	}
	spec.DeliveryBudget = "1m"
	spec.PolicySource = "test.rego"
	if _, err := Prepare(suite); err == nil {
		t.Fatal("missing policy")
	}
	data := []byte("package test\n")
	if err := os.WriteFile(filepath.Join(root, spec.PolicySource), data, 0600); err != nil {
		t.Fatal(err)
	}
	q, err := Prepare(suite)
	if err != nil || q.PolicySHA != hash(data) || q.DeliveryMS != 60000 {
		t.Fatalf("facts %v: %v", q, err)
	}
}
func TestDeriveRejectsAmbiguousHTTP(t *testing.T) {
	req := func(method, path string, fields object) w.LoweredOperation {
		return w.LoweredOperation{OperationType: "http.requestJson", With: object{"method": method, "path": path, "expectedFields": fields, "expectedStatus": 200, "retryWrites": false, "body": "{}"}}
	}
	const base = "/workflowExecutionInfo/"
	run := object{base + "execution/workflowId": "test", base + "execution/runId": "exec", base + "status": "WORKFLOW_EXECUTION_STATUS_COMPLETED"}
	decision := object{"/result": false}
	for _, op := range []w.LoweredOperation{
		req("GET", "/api/v1/namespaces/dev/workflows/test", run),
		req("GET", "/api/v1/namespaces/dev/workflows/test?execution.runId=other", run),
		req("POST", "/v1/data/test", object{"/result": "false"}),
		req("POST", "/unrelated", decision),
		req("POST", "/v1/data/", decision),
	} {
		if _, _, _, err := classify(&Plan{}, op); err == nil {
			t.Errorf("accepted %v", op.With)
		}
	}
	for expected, op := range map[string]w.LoweredOperation{"decision": req("POST", "/v1/data/test", decision), "workflow": req("GET", "/api/v1/namespaces/dev/workflows/test?execution.runId=exec", run)} {
		if role, _, _, err := classify(&Plan{}, op); err != nil || role != expected {
			t.Errorf("role %s err %v", role, err)
		}
	}
}
func TestNoOrphanWitnesses(t *testing.T) {
	for _, c := range []connections{{snapshot: object{}}, {publisher: "id"}, {event: true, publisher: "id"}, {queue: "q"}, {archive: true}, {document: true}} {
		if c.closed() {
			t.Errorf("accepted incomplete observations: %+v", c)
		}
	}
	var c connections
	seed := func(v string) w.LoweredOperation { return w.LoweredOperation{With: object{"correlationId": v}} }
	if !c.accept("archive", seed("x"), &Plan{}) || c.accept("documents", seed("y"), &Plan{}) || !c.accept("documents", seed("x"), &Plan{}) || !c.closed() {
		t.Error("historical join")
	}
}

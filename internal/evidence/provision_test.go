package evidence

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestFixtureInputsAreIndependent(t *testing.T) {
	s := collectorRun(t)
	facts := seeds{CacheValue: "active", User: "unrelated"}
	original, scope, err := provision(s.plan, facts)
	if err != nil || scope.User != "" || original["cache"]["value"] != "active" || len(original) != 2 {
		t.Fatal(original, scope, err)
	}
	child(s.plan.Steps[1].Evidence, "input")["equals"] = "inactive"
	child(s.plan.Steps[0].Evidence, "input")["expectedFields"] = object{"/result": false}
	altered, _, err := provision(s.plan, facts)
	if err != nil || !equalJSON(altered, original) {
		t.Fatalf("oracle changed preparation: %v", err)
	}
	facts.CacheValue = ""
	if _, _, err = provision(s.plan, facts); err == nil {
		t.Fatal("missing seed accepted")
	}
}
func TestFixtureScopeAndConflicts(t *testing.T) {
	out := requests{}
	for i := 0; i < 2; i++ {
		if err := addRequest(out, "users", object{"run": "r-1"}); err != nil {
			t.Fatal(err)
		}
	}
	if len(out) != 1 {
		t.Fatal("repeated request")
	}
	if addRequest(out, "users", object{"run": "r-2"}) == nil || out["users"]["run"] != "r-1" {
		t.Fatal("conflicting identity merged")
	}
	for _, bad := range []string{"", "..", "a/b", "a'b", "x\n", "x:y", strings.Repeat("x", 130)} {
		if addRequest(out, "queue", object{"exchange": bad}) == nil {
			t.Fatal("invalid field accepted")
		}
	}
	if addRequest(out, "cache", object{"key": "cache:user-123"}) != nil {
		t.Fatal("redis key")
	}
}
func TestUnsupportedFixtureInputs(t *testing.T) {
	for _, role := range []string{"unknown", "users", "series", "decision", "workflow", "queue", "documents", "archive"} {
		p := Plan{Steps: []Step{{Capability: role, Evidence: object{"input": object{}}}}}
		if _, _, err := provision(p, seeds{}); err == nil {
			t.Fatalf("accepted %s", role)
		}
	}
}
func TestManagedFixtureReceiptBindsRequests(t *testing.T) {
	s := collectorRun(t)
	req, _, err := provision(s.plan, seeds{CacheValue: "active"})
	if err != nil {
		t.Fatal(err)
	}
	s.requests = req
	if s.target(s.fixtureTarget) == nil {
		t.Fatal("missing requests accepted")
	}
	s.fixtureTarget.Fixture.Requests = req
	if err = s.target(s.fixtureTarget); err != nil {
		t.Fatal(err)
	}
	s.fixtureTarget.Fixture.Requests = requests{"cache": object{"value": "inactive"}}
	if s.target(s.fixtureTarget) == nil {
		t.Fatal("wrong requests accepted")
	}
}
func TestFixturePlanningRefusals(t *testing.T) {
	s := collectorRun(t)
	input := filepath.Join(t.TempDir(), "seeds.json")
	for _, body := range []string{`{"cacheValue":"active","checks":[]}`, `{}`, `{} {}`, `{"cacheValue":"active"}`} {
		if err := os.WriteFile(input, []byte(body), 0600); err != nil {
			t.Fatal(err)
		}
		root := t.TempDir()
		if err := CompileFixtures(root, []string{s.base}, input); err == nil {
			t.Fatal("foreign context or unsupported seeds accepted")
		}
		if _, err := os.Stat(filepath.Join(root, "provision.json")); !os.IsNotExist(err) {
			t.Fatal("published partial plan")
		}
	}
	if CompileFixtures(t.TempDir(), nil, input) == nil {
		t.Fatal("empty suite accepted")
	}
}

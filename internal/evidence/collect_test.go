package evidence

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"testing"
)

// Build an independent two-operation workspace, admission records and raw
// responses. The test runs offline without archived reference data.
type sampleRun struct {
	work
	base, dir, path string
	fixtureTarget   targetRecord
	records         []stepRecord
}

func testBytes(t *testing.T, v any) []byte {
	t.Helper()
	b, err := json.Marshal(v)
	if err != nil {
		t.Fatal(err)
	}
	return b
}

func testObject(t *testing.T, v any) object {
	t.Helper()
	var result object
	if err := strict(testBytes(t, v), &result); err != nil {
		t.Fatal(err)
	}
	return result
}

func (s sampleRun) save(t *testing.T) {
	t.Helper()
	done := object{"digest": s.plan.Digest, "clusterUID": s.fixtureTarget.ClusterUID, "namespaceUID": s.fixtureTarget.NamespaceUID, "steps": len(s.records)}
	for name, value := range map[string]any{"target.json": s.fixtureTarget, "complete.json": done, recordName(0): s.records[0], recordName(1): s.records[1]} {
		if err := retain(s.dir, name, value); err != nil {
			t.Fatal(err)
		}
	}
}

func collectorRun(t *testing.T) sampleRun {
	t.Helper()
	s := sampleRun{base: t.TempDir(), dir: t.TempDir()}
	s.path = filepath.Join(s.base, "obligations.json")
	write := func(name string, v any) string {
		t.Helper()
		path := filepath.Join(s.base, name)
		if err := os.MkdirAll(filepath.Dir(path), 0700); err != nil {
			t.Fatal(err)
		}
		b := testBytes(t, v)
		if err := os.WriteFile(path, b, 0600); err != nil {
			t.Fatal(err)
		}
		return hash(b)
	}
	const ns = "spex-test"
	p := Plan{Scenario: "verify", RunID: "first"}
	q := qualification{Version: "spex.suite.v0.2", PolicySHA: hash([]byte("test policy"))}
	write("qualification.json", q)
	var index []object
	for _, action := range []struct {
		id, kind, provider, role string
		input                    object
	}{
		{"policy", "http.requestJson", "http", "decision", object{"method": "POST", "path": "/v1/data/test", "retryWrites": false, "body": "{}", "expectedStatus": 200, "expectedFields": object{"/result": true}}},
		{"lookup", "redis.assertValueEquals", "redis", "cache", object{"key": "a", "equals": "active"}},
	} {
		id, kind := action.id, action.kind
		file := id + ".operation.json"
		write(filepath.Join("rendered", "operations", file), object{"operationId": id, "operationType": kind, "provider": action.provider, "with": action.input, "timeout": "1s", "binding": object{"name": action.role, "with": object{"uri": "redis://test"}}})
		labels := object{"spex/owned": "true", "spex/run-id": p.RunID, "spex/scenario": p.Scenario, "spex/operation-id": id, "spex/operation-type": kind}
		probe := object{"name": "probe", "image": "tested", "args": []string{"--operation-file=/spex/input/" + file},
			"volumeMounts": []object{{"name": "operation-input", "mountPath": "/spex/input", "readOnly": true}}}
		spec := object{"serviceAccountName": "probe", "containers": []object{probe},
			"volumes": []object{{"name": "operation-input", "configMap": object{"name": "input"}}}}
		job := object{"kind": "Job", "metadata": object{"name": id, "namespace": ns, "labels": labels}, "spec": object{"template": object{"spec": spec}}}
		write(id+".yaml", job)
		index = append(index, object{"operationId": id, "operationType": kind, "jobName": id, "generatedFiles": []string{id + ".yaml"}})
	}
	write("step-map.yaml", object{"metadata": object{"scenario": p.Scenario, "runId": p.RunID},
		"spec": object{"namespace": ns, "kubeContext": "kind-testing", "steps": index}})
	var err error
	if p, err = derive(s.base, q); err != nil {
		t.Fatal(err)
	}
	write("obligations.json", p)
	if s.work, err = loadWork(s.path); err != nil {
		t.Fatal(err)
	}
	f := fixture{API: "spex.fixture.v1", Digest: p.Digest, Cluster: "cluster", Namespace: "namespace", Context: "kind-testing", Checks: map[string]string{}}
	for _, gate := range p.Gates {
		if gate == "context/kind-testing" || gate == "retain-operation-results-before-cleanup" || gate == "monotonic-run-timeline" {
			continue
		}
		f.Checks[gate] = "owned fixture"
	}
	s.fixtureTarget = targetRecord{Fixture: f, ClusterUID: f.Cluster, NamespaceUID: f.Namespace, InputUID: "input-uid"}
	for i, a := range p.Steps {
		job := testObject(t, s.jobs[i])
		m := child(job, "metadata")
		m["uid"] = "job-" + a.ID
		job["status"] = object{"succeeded": 1, "conditions": []object{{"type": "Complete", "status": "True"}}}
		pm := testObject(t, m)
		pm["name"], pm["uid"] = "pod-"+a.ID, "uid-"+a.ID
		pm["ownerReferences"] = []object{{"kind": "Job", "name": a.ID, "uid": m["uid"], "controller": true}}
		status := object{"name": "probe", "imageID": "image", "restartCount": 0, "state": object{"terminated": object{"exitCode": 0}}}
		pod := object{"metadata": pm, "spec": child(job, "spec", "template", "spec"),
			"status": object{"phase": "Succeeded", "containerStatuses": []object{status}}}
		result := object{"statusCode": 200, "body": `{"result":true}`}
		if i == 1 {
			result = object{"key": "a", "value": "active"}
		} else {
			env := only(only(child(pod, "spec"), "containers"), "env")
			if env["name"] != "SPEX_EVIDENCE_JSONL" || env["value"] != "1" {
				t.Fatal("HTTP result export missing")
			}
		}
		envelope := Envelope{OperationID: a.ID, OperationType: a.Type, Provider: str(a.Evidence, "provider"), Status: "passed", Result: result}
		start := int64(123 + i*500000000)
		s.records = append(s.records, stepRecord{Digest: p.Digest, JobUID: meta(job, "uid"), PodUID: meta(pod, "uid"), ImageID: "image", InputUID: s.fixtureTarget.InputUID,
			Job: testObject(t, job), Pod: testObject(t, pod), Result: testBytes(t, envelope), StartNS: start, EndNS: start + 500000000})
	}
	s.save(t)
	return s
}

func TestCollectorTargetAndInputs(t *testing.T) {
	s := collectorRun(t)
	if err := s.target(s.fixtureTarget); err != nil {
		t.Fatal(err)
	}
	for label, change := range map[string]func(*targetRecord){
		"different cluster":   func(r *targetRecord) { r.ClusterUID = "other" },
		"different namespace": func(r *targetRecord) { r.NamespaceUID = "other" },
		"different context":   func(r *targetRecord) { r.Fixture.Context = "kind-another" },
		"foreign plan":        func(r *targetRecord) { r.Fixture.Digest = "other" },
		"missing gate":        func(r *targetRecord) { delete(r.Fixture.Checks, "cache/get") },
		"empty check":         func(r *targetRecord) { r.Fixture.Checks["cache/get"] = " " },
		"extra check":         func(r *targetRecord) { r.Fixture.Checks["unplanned"] = "extra" },
	} {
		var r targetRecord
		if err := strict(testBytes(t, s.fixtureTarget), &r); err != nil {
			t.Fatal(err)
		}
		change(&r)
		if s.target(r) == nil {
			t.Errorf("accepted %s", label)
		}
	}
	cm := testObject(t, object{"metadata": object{"name": "input", "namespace": "spex-test", "uid": "source"}, "immutable": true, "data": s.data})
	if !s.inputs(cm, "source") || s.inputs(cm, "replaced") {
		t.Fatal("input UID check")
	}
	cm["immutable"] = false
	if s.inputs(cm, "source") {
		t.Fatal("mutable input")
	}
	cm["immutable"] = true
	child(cm, "data")["lookup.operation.json"] = "changed"
	if s.inputs(cm, "source") {
		t.Fatal("changed input")
	}
}

func TestCollectorAdmissionAndIdentity(t *testing.T) {
	s := collectorRun(t)
	if o, err := s.observation(0, s.fixtureTarget, s.records[0]); err != nil || o.Status != "passed" {
		t.Fatalf("healthy control: %+v %v", o, err)
	}
	for label, change := range map[string]func(*stepRecord, object, object){
		"wrong job UID":  func(r *stepRecord, _, _ object) { r.JobUID = "other" },
		"wrong pod UID":  func(r *stepRecord, _, _ object) { r.PodUID = "other" },
		"wrong input":    func(r *stepRecord, _, _ object) { r.InputUID = "other" },
		"wrong image ID": func(r *stepRecord, _, _ object) { r.ImageID = "other" },
		"foreign job":    func(r *stepRecord, _, _ object) { child(r.Job, "metadata", "labels")["spex/run-id"] = "other" },
		"foreign pod":    func(r *stepRecord, _, _ object) { child(r.Pod, "metadata")["namespace"] = "other" },
		"owner":          func(r *stepRecord, _, _ object) { only(child(r.Pod, "metadata"), "ownerReferences")["uid"] = "other" },
		"restarted": func(r *stepRecord, _, _ object) {
			only(child(r.Pod, "status"), "containerStatuses")["restartCount"] = 1
		},
		"admitted command": func(r *stepRecord, _, _ object) {
			only(child(r.Job, "spec", "template", "spec"), "containers")["command"] = []any{"changed"}
		},
		"environment":      func(_ *stepRecord, _, c object) { delete(c, "env") },
		"init container":   func(_ *stepRecord, p, _ object) { p["initContainers"] = []any{object{}} },
		"different volume": func(_ *stepRecord, p, _ object) { child(only(p, "volumes"), "configMap")["name"] = "changed" },
		"mount":            func(_ *stepRecord, _, c object) { only(c, "volumeMounts")["mountPath"] = "/other" },
		"writable input":   func(_ *stepRecord, _, c object) { only(c, "volumeMounts")["readOnly"] = false },
		"ambiguous terminal": func(r *stepRecord, _, _ object) {
			m := child(r.Job, "status")
			m["conditions"] = append(entries(m, "conditions"), object{"type": "Failed", "status": "True"})
		},
		"wrong envelope": func(r *stepRecord, _, _ object) { r.Result = s.records[1].Result },
		"reversed time":  func(r *stepRecord, _, _ object) { r.EndNS = r.StartNS - 1 },
		"negative time":  func(r *stepRecord, _, _ object) { r.StartNS = -1 },
	} {
		var r stepRecord
		if err := strict(testBytes(t, s.records[0]), &r); err != nil {
			t.Fatal(err)
		}
		spec := child(r.Pod, "spec")
		change(&r, spec, only(spec, "containers"))
		if _, err := s.observation(0, s.fixtureTarget, r); err == nil {
			t.Errorf("accepted %s", label)
		}
	}
}

func TestCollectorLogEnvelope(t *testing.T) {
	raw := string(collectorRun(t).records[0].Result)
	if b, err := oneResult([]byte("log line\n" + raw + "\n")); err != nil || string(b) != raw {
		t.Fatal(err)
	}
	for _, sample := range []string{"", "no result", "{}", raw + "\n" + raw, raw + "\n{", raw + "{}"} {
		if _, err := oneResult([]byte(sample)); err == nil {
			t.Fatal("accepted absent, duplicate or invalid envelope")
		}
	}
}

func TestCollectorMismatches(t *testing.T) {
	s := collectorRun(t)
	for _, tc := range []struct {
		step             int
		result           object
		diagnostic, want string
	}{
		{0, object{"statusCode": 200, "body": `{"result":false}`}, "predicate", "mismatch"},
		{0, object{"statusCode": 503, "body": "{}"}, "unreachable", "unavailable"},
		{0, object{"statusCode": 200, "body": "{"}, "broken JSON", "unavailable"},
		{1, object{}, `redis key "a" value "inactive" does not equal "active"`, "mismatch"},
		{1, object{}, "connection refused", "unavailable"},
	} {
		var r stepRecord
		if err := strict(testBytes(t, s.records[tc.step]), &r); err != nil {
			t.Fatal(err)
		}
		r.Job["status"] = object{"conditions": []any{object{"type": "Failed", "status": "True"}}}
		status := child(r.Pod, "status")
		status["phase"] = "Failed"
		child(only(status, "containerStatuses"), "state", "terminated")["exitCode"] = 1
		var env Envelope
		if err := strict(r.Result, &env); err != nil {
			t.Fatal(err)
		}
		env.Status, env.Result, env.Diagnostics = "failed", tc.result, []object{{"message": tc.diagnostic}}
		r.Result = testBytes(t, env)
		if o, err := s.observation(tc.step, s.fixtureTarget, r); err != nil || o.Status != tc.want {
			t.Errorf("%s: %+v %v", tc.diagnostic, o, err)
		}
	}
}

func TestCollectorClock(t *testing.T) {
	s := collectorRun(t)
	// Inject a 1s limit only in the evaluator unit test.
	s.plan.BudgetMS = 1000
	s.plan.Digest, _ = PlanDigest(s.plan)
	s.fixtureTarget.Fixture.Digest = s.plan.Digest
	for i := range s.records {
		s.records[i].Digest = s.plan.Digest
	}
	check := func(want string) {
		t.Helper()
		s.save(t)
		r, err := s.reconstruct(s.dir)
		if err != nil || Evaluate(s.plan, r).Status != want {
			t.Fatalf("want %s, got %+v %v", want, Evaluate(s.plan, r), err)
		}
	}
	check("passed")
	s.records[1].EndNS++
	check("failed")
	s.records[1].StartNS--
	s.save(t)
	if _, err := s.reconstruct(s.dir); err == nil {
		t.Fatal("one nanosecond overlap accepted")
	}
}

func TestCollectorReplay(t *testing.T) {
	s := collectorRun(t)
	receipt, err := s.reconstruct(s.dir)
	if err != nil {
		t.Fatal(err)
	}
	if err := retain(s.dir, "receipt.json", receipt); err != nil {
		t.Fatal(err)
	}
	verify := func(want string) {
		t.Helper()
		var b bytes.Buffer
		err := Evidence(t.Context(), []string{"verify", "--plan", s.path, "--out", s.dir}, &b)
		var v Verdict
		if strict(b.Bytes(), &v) != nil || v.Status != want || (err == nil) != (want == "passed") {
			t.Fatalf("expected %s, got %s %v", want, b.String(), err)
		}
	}
	verify("passed")
	for _, name := range []string{"receipt.json", "target.json", "complete.json", recordName(0), recordName(1)} {
		path := filepath.Join(s.dir, name)
		original, err := os.ReadFile(path)
		if err != nil {
			t.Fatal(err)
		}
		if err := os.Remove(path); err != nil {
			t.Fatal(err)
		}
		verify("inconclusive")
		if err := os.WriteFile(path, original, 0600); err != nil {
			t.Fatal(err)
		}
	}
	for _, name := range []string{"qualification.json", "obligations.json", "step-map.yaml", "policy.yaml", "rendered/operations/lookup.operation.json"} {
		path := filepath.Join(s.base, name)
		original, err := os.ReadFile(path)
		if err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, []byte("{}"), 0600); err != nil {
			t.Fatal(err)
		}
		verify("inconclusive")
		if err := os.WriteFile(path, original, 0600); err != nil {
			t.Fatal(err)
		}
	}
	s.records[0].EndNS--
	s.save(t)
	verify("inconclusive")
	s.records[0].EndNS++
	s.save(t)
	verify("passed")
	receipt.Steps[0].Ref = "unrelated"
	if err := retain(s.dir, "receipt.json", receipt); err != nil {
		t.Fatal(err)
	}
	verify("inconclusive")
}

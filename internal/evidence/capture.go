package evidence

import (
	"bytes"
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strings"
)

func terminal(job object) string {
	state := ""
	for _, c := range entries(child(job, "status"), "conditions") {
		x, _ := c.(object)
		t := str(x, "type")
		if x["status"] == "True" && (t == "Complete" || t == "Failed") {
			if state != "" {
				return "ambiguous"
			}
			state = t
		}
	}
	return state
}
func oneResult(raw []byte) (json.RawMessage, error) {
	var found json.RawMessage
	for _, line := range bytes.Split(raw, []byte{'\n'}) {
		line = bytes.TrimSpace(line)
		if !bytes.HasPrefix(line, []byte("{")) {
			continue
		}
		var e Envelope
		if found != nil || strict(line, &e) != nil || blank(e.OperationID) || e.Result == nil {
			return nil, fmt.Errorf("invalid or duplicate probe envelope")
		}
		found = line
	}
	if found == nil {
		return nil, fmt.Errorf("missing probe envelope")
	}
	return found, nil
}
func (w work) target(t targetRecord) error {
	p, f := w.plan, t.Fixture
	if f.API != "spex.fixture.v1" || p.Digest != f.Digest || f.Context != w.index.Spec.Context || blank(f.Cluster) || blank(f.Namespace) || t.ClusterUID != f.Cluster || t.NamespaceUID != f.Namespace || f.Cluster == f.Namespace {
		return fmt.Errorf("unverified cluster or fixture identity")
	}
	if !equalJSON(w.requests, f.Requests) {
		return fmt.Errorf("fixture requests differ from mandatory setup")
	}
	checks := map[string]bool{}
	for _, g := range p.Gates {
		switch g {
		case "context/" + f.Context, "monotonic-run-timeline", "retain-operation-results-before-cleanup":
			continue
		}
		if blank(f.Checks[g]) || checks[g] {
			return fmt.Errorf("unverified fixture gate %s", g)
		}
		checks[g] = true
	}
	if len(checks) != len(f.Checks) {
		return fmt.Errorf("unexpected fixture evidence")
	}
	return nil
}
func (w work) bound(i int, r stepRecord) bool {
	p, s := w.plan, w.plan.Steps[i]
	want := w.jobs[i]
	name := meta(want, "name")
	if r.JobUID == "" || r.PodUID == "" || r.ImageID == "" || r.JobUID != meta(r.Job, "uid") || r.PodUID != meta(r.Pod, "uid") || meta(r.Job, "name") != name || !validName.MatchString(meta(r.Pod, "name")) {
		return false
	}
	for _, m := range []object{r.Job, r.Pod} {
		if meta(m, "namespace") != w.index.Spec.Namespace || !labelsOK(m, p, s) {
			return false
		}
	}
	owner := only(child(r.Pod, "metadata"), "ownerReferences")
	if owner["kind"] != "Job" || owner["name"] != name || owner["uid"] != r.JobUID || owner["controller"] != true {
		return false
	}
	expected := child(want, "spec", "template", "spec")
	probe := only(expected, "containers")
	for _, spec := range []object{child(r.Job, "spec", "template", "spec"), child(r.Pod, "spec")} {
		c := only(spec, "containers")
		if c == nil || spec["serviceAccountName"] != expected["serviceAccountName"] || inputName(spec) != w.inputName || len(entries(spec, "initContainers")) != 0 {
			return false
		}
		for _, key := range []string{"name", "image", "args", "command", "env"} {
			if !equalJSON(probe[key], c[key]) {
				return false
			}
		}
		mount := named(c, "volumeMounts", "operation-input")
		if mount["mountPath"] != "/spex/input" || mount["readOnly"] != true || mount["subPath"] != nil {
			return false
		}
	}
	status := only(child(r.Pod, "status"), "containerStatuses")
	term := child(status, "state", "terminated")
	if status["name"] != "probe" || status["imageID"] != r.ImageID || natural(status["restartCount"]) != 0 || natural(term["exitCode"]) < 0 {
		return false
	}
	ok := terminal(r.Job) == "Complete" && child(r.Pod, "status")["phase"] == "Succeeded" && natural(term["exitCode"]) == 0 && natural(child(r.Job, "status")["succeeded"]) == 1
	failed := terminal(r.Job) == "Failed" && child(r.Pod, "status")["phase"] == "Failed" && natural(term["exitCode"]) > 0
	return ok || failed
}
func recordName(i int) string { return fmt.Sprintf("step-%02d.json", i+1) }
func ref(name string, v any) string {
	b, _ := json.Marshal(v)
	return name + "#sha256=" + hash(b)
}
func (w work) observation(i int, t targetRecord, r stepRecord) (Observation, error) {
	s := w.plan.Steps[i]
	var e Envelope
	if r.Digest != w.plan.Digest || t.InputUID == "" || r.InputUID != t.InputUID || !w.bound(i, r) || r.StartNS < 0 || r.EndNS < r.StartNS || strict(r.Result, &e) != nil || e.OperationID != s.ID || e.OperationType != s.Type || e.Provider != s.Evidence["provider"] || e.Result == nil {
		return Observation{}, fmt.Errorf("unbound evidence at %s", s.ID)
	}
	status := "unavailable"
	if terminal(r.Job) == "Complete" && e.Status == "passed" {
		status = "passed"
	}
	if terminal(r.Job) == "Failed" && e.Status == "failed" {
		// Endpoint unavailability alone cannot contradict an application assertion.
		if s.Type == "http.requestJson" && natural(e.Result["statusCode"]) == 200 && json.Valid([]byte(str(e.Result, "body"))) && !supports(s, e.Result, nil, nil, w.plan.RunID) {
			status = "mismatch"
		}
		if s.Type == "redis.assertValueEquals" && len(e.Diagnostics) == 1 {
			in, _ := s.Evidence["input"].(object)
			msg := str(e.Diagnostics[0], "message")
			if strings.HasPrefix(msg, fmt.Sprintf("redis key %q value ", in["key"])) && strings.HasSuffix(msg, fmt.Sprintf(" does not equal %q", in["equals"])) {
				status = "mismatch"
			}
		}
	}
	begin, end := r.StartNS/1e6, r.EndNS/1e6
	o := Observation{ID: s.ID, Type: s.Type, InputHash: s.InputHash, Ref: ref(recordName(i), r), Envelope: e, Status: status, StartMS: &begin, EndMS: &end}
	if s.Type == "redpanda.snapshotOffsets" {
		in, _ := s.Evidence["input"].(object)
		l := child(r.Offsets, "metadata", "labels")
		var snap Snapshot
		if meta(r.Offsets, "name") != in["offsetsConfigMap"] || meta(r.Offsets, "namespace") != w.index.Spec.Namespace || meta(r.Offsets, "uid") == "" || l["spex/scenario"] != w.plan.Scenario || l["spex/run-id"] != w.plan.RunID || strict([]byte(str(child(r.Offsets, "data"), "offsets.json")), &snap) != nil {
			return o, fmt.Errorf("missing or foreign offsets")
		}
		o.Snapshot = &snap
	} else if r.Offsets != nil {
		return o, fmt.Errorf("unexpected snapshot")
	}
	return o, nil
}
func (w work) reconstruct(dir string) (r Receipt, err error) {
	p := w.plan
	var t targetRecord
	if err = rawFile(filepath.Join(dir, "target.json"), &t); err != nil {
		return
	}
	if err = w.target(t); err != nil {
		return
	}
	var done object
	if err = rawFile(filepath.Join(dir, "complete.json"), &done); err != nil {
		return
	}
	if done["digest"] != p.Digest || done["clusterUID"] != t.ClusterUID || done["namespaceUID"] != t.NamespaceUID || natural(done["steps"]) != int64(len(p.Steps)) {
		return r, fmt.Errorf("inconsistent completion record")
	}
	r = Receipt{APIVersion: "spex.receipt.v1", Environment: p.Environment, RunID: p.RunID, Scenario: p.Scenario, Digest: p.Digest}
	for _, g := range p.Gates {
		proof := ref("target.json", t)
		if g == "monotonic-run-timeline" || g == "retain-operation-results-before-cleanup" {
			proof = ref("complete.json", done)
		}
		r.Gates = append(r.Gates, Gate{ID: g, Ref: proof})
	}
	var end, first int64 = -1, -1
	for i, s := range p.Steps {
		var rec stepRecord
		if err = rawFile(filepath.Join(dir, recordName(i)), &rec); err != nil {
			return
		}
		if rec.StartNS < end {
			return r, fmt.Errorf("overlapping or reversed observation")
		}
		if first < 0 && s.Type != "redpanda.snapshotOffsets" {
			first = rec.StartNS
		}
		end = rec.EndNS
		o, e := w.observation(i, t, rec)
		if e != nil {
			return r, e
		}
		r.Steps = append(r.Steps, o)
	}
	// Round the measured interval up so a sub-millisecond overrun cannot pass.
	if first >= 0 {
		span := end - first
		elapsed := span / 1e6
		if span%1e6 != 0 {
			elapsed++
		}
		last := first/1e6 + elapsed
		r.Steps[len(r.Steps)-1].EndMS = &last
	}
	return r, nil
}

func Evidence(ctx context.Context, args []string, out io.Writer) error {
	if len(args) == 0 || !slices.Contains([]string{"collect", "verify"}, args[0]) {
		return fmt.Errorf("usage: spex evidence collect|verify")
	}
	fs := flag.NewFlagSet(args[0], flag.ContinueOnError)
	fs.SetOutput(io.Discard)
	path := fs.String("plan", "", "trusted obligations.json")
	dir := fs.String("out", "", "evidence directory")
	collect := args[0] == "collect"
	var config, proof string
	if collect {
		fs.StringVar(&config, "kubeconfig", "", "dedicated Kind kubeconfig")
		fs.StringVar(&proof, "fixture", "", "fixture observations for this plan")
	}
	if fs.Parse(args[1:]) != nil || fs.NArg() != 0 || *path == "" || *dir == "" || collect && (config == "" || proof == "") {
		return fmt.Errorf("need --plan and --out, plus --kubeconfig and --fixture for collect")
	}
	w, e := loadWork(*path)
	v := Verdict{Status: "inconclusive"}
	if e == nil && collect {
		var f fixture
		e = rawFile(proof, &f)
		if e == nil {
			e = os.Mkdir(*dir, 0700)
		}
		if e == nil {
			e = w.collect(ctx, kube{config, w.index.Spec.Context}, f, *dir)
		}
	}
	if e == nil {
		var r Receipt
		r, e = w.reconstruct(*dir)
		if e == nil {
			path := filepath.Join(*dir, "receipt.json")
			if collect {
				e = retain(*dir, "receipt.json", r)
			} else {
				var claimed Receipt
				if e = rawFile(path, &claimed); e == nil && !equalJSON(r, claimed) {
					e = fmt.Errorf("retained receipt differs from observations")
				}
			}
		}
		if e == nil {
			v = Evaluate(w.plan, r)
		}
	}
	if e != nil {
		v.Reason = e.Error()
	}
	if err := json.NewEncoder(out).Encode(v); err != nil {
		return err
	}
	if v.Status != "passed" {
		return fmt.Errorf("%s: %s", v.Status, v.Reason)
	}
	return nil
}

// Collection and replay both require the compiler-derived plan.
package evidence

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"time"

	"gopkg.in/yaml.v3"
)

type liveMap struct {
	Metadata struct {
		Scenario string
		Run      string `yaml:"runId"`
	}
	Spec struct {
		Namespace string
		Context   string `yaml:"kubeContext"`
		Steps     []struct {
			ID    string   `yaml:"operationId"`
			Type  string   `yaml:"operationType"`
			Name  string   `yaml:"jobName"`
			Files []string `yaml:"generatedFiles"`
		}
	}
}
type work struct {
	requests  requests
	plan      Plan
	index     liveMap
	jobs      []object
	data      map[string]string
	inputName string
}
type fixture struct {
	Requests  requests          `json:"requests,omitempty"`
	API       string            `json:"apiVersion"`
	Digest    string            `json:"digest"`
	Cluster   string            `json:"clusterUID"`
	Namespace string            `json:"namespaceUID"`
	Context   string            `json:"context"`
	Checks    map[string]string `json:"checks"`
}
type targetRecord struct {
	Fixture                            fixture
	ClusterUID, NamespaceUID, InputUID string
}
type stepRecord struct {
	Digest, JobUID, PodUID, ImageID, InputUID string
	Job, Pod                                  object
	Result                                    json.RawMessage
	Offsets                                   object `json:",omitempty"`
	StartNS, EndNS                            int64
}

func strict(raw []byte, v any) error {
	d := json.NewDecoder(bytes.NewReader(raw))
	d.UseNumber()
	d.DisallowUnknownFields()
	if err := d.Decode(v); err != nil {
		return err
	}
	if d.Decode(new(any)) != io.EOF {
		return fmt.Errorf("extra JSON")
	}
	return nil
}
func rawFile(path string, v any) error {
	b, e := os.ReadFile(path)
	if e != nil {
		return e
	}
	return strict(b, v)
}
func retain(dir, name string, v any) error {
	b, e := json.MarshalIndent(v, "", "  ")
	if e != nil {
		return e
	}
	return os.WriteFile(filepath.Join(dir, name), append(b, '\n'), 0600)
}
func child(m object, keys ...string) object {
	for _, key := range keys {
		m, _ = m[key].(object)
	}
	return m
}
func entries(m object, k string) []any { a, _ := m[k].([]any); return a }
func only(m object, k string) object {
	a := entries(m, k)
	if len(a) != 1 {
		return nil
	}
	x, _ := a[0].(object)
	return x
}
func named(m object, k, name string) object {
	var selected object
	for _, item := range entries(m, k) {
		x, _ := item.(object)
		if str(x, "name") == name {
			if selected != nil {
				return nil
			}
			selected = x
		}
	}
	return selected
}
func meta(m object, k string) string { return str(child(m, "metadata"), k) }
func inputName(podSpec object) string {
	return str(child(named(podSpec, "volumes", "operation-input"), "configMap"), "name")
}

var validName = regexp.MustCompile("^[a-z0-9][a-z0-9.-]*$")

func loadWork(path string) (w work, err error) {
	dir := filepath.Dir(path)
	if err = rawFile(path, &w.plan); err != nil {
		return
	}
	p := w.plan
	digest, e := PlanDigest(p)
	if e != nil || p.Digest != digest || p.APIVersion != "spex.plan.v1" || p.Environment != "kind" || blank(p.RunID) || blank(p.Scenario) || len(p.Steps) == 0 || p.BudgetMS < 0 || blank(p.TargetHash) {
		return w, fmt.Errorf("invalid or unsupported Kind plan")
	}
	raw, e := os.ReadFile(filepath.Join(dir, "step-map.yaml"))
	if e != nil {
		return w, e
	}
	if e = yaml.Unmarshal(raw, &w.index); e != nil {
		return w, e
	}
	x := w.index.Spec
	if x.Namespace != "spex-test" || !strings.HasPrefix(x.Context, "kind-") || !slices.Contains(p.Gates, "context/"+x.Context) || !slices.Contains(p.Gates, "isolation/exclusive-cluster/"+x.Namespace) || !slices.Contains(p.Gates, "release/delete-owned-cluster") || w.index.Metadata.Run != p.RunID || w.index.Metadata.Scenario != p.Scenario || len(x.Steps) != len(p.Steps) {
		return w, fmt.Errorf("plan and workspace disagree")
	}
	w.data = map[string]string{}
	for i, s := range p.Steps {
		m := x.Steps[i]
		if m.ID != s.ID || m.Type != s.Type || !validName.MatchString(m.Name) || len(m.Files) == 0 || !filepath.IsLocal(m.Files[0]) || !validName.MatchString(s.ID) {
			return w, fmt.Errorf("invalid step map entry %d", i)
		}
		file := s.ID + ".operation.json"
		op, err := os.ReadFile(filepath.Join(dir, "rendered", "operations", file))
		var lowered object
		if err != nil || hash(op) != s.InputHash || strict(op, &lowered) != nil || str(lowered, "operationId") != s.ID || str(lowered, "operationType") != s.Type || str(lowered, "provider") != s.Evidence["provider"] || !equalJSON(lowered["with"], s.Evidence["input"]) {
			return w, fmt.Errorf("changed input at %s", s.ID)
		}
		if _, ok := w.data[file]; ok {
			return w, fmt.Errorf("duplicated step %s", s.ID)
		}
		w.data[file] = string(op)
		b, err := os.ReadFile(filepath.Join(dir, m.Files[0]))
		var job object
		if err != nil || hash(b) != str(s.Evidence, "jobHash") || yaml.Unmarshal(b, &job) != nil || job["kind"] != "Job" || meta(job, "name") != m.Name || meta(job, "namespace") != x.Namespace || !labelsOK(job, p, s) {
			return w, fmt.Errorf("changed job at %s", s.ID)
		}
		pod := child(job, "spec", "template", "spec")
		c := only(pod, "containers")
		name := inputName(pod)
		if !validName.MatchString(name) || i > 0 && name != w.inputName || c["name"] != "probe" || !slices.Contains(entries(c, "args"), any("--operation-file=/spex/input/"+file)) {
			return w, fmt.Errorf("unexpected probe wiring")
		}
		w.inputName = name
		if s.Type == "http.requestJson" {
			c["env"] = append(entries(c, "env"), object{"name": "SPEX_EVIDENCE_JSONL", "value": "1"})
		}
		w.jobs = append(w.jobs, job)
	}
	var q qualification
	if err = rawFile(filepath.Join(dir, "qualification.json"), &q); err != nil {
		return w, err
	}
	mandatory, e := derive(dir, q)
	if e != nil {
		return w, e
	}
	if q.DeliveryMS != p.BudgetMS || q.PolicySHA != "" && !slices.Contains(p.Gates, "loaded-policy-source/"+q.PolicySHA) || mandatory.Digest != p.Digest {
		return w, fmt.Errorf("plan differs from mandatory native obligations")
	}
	if q.Setup != nil {
		req, scope, err := provision(p, *q.Setup)
		if err != nil || !equalJSON(scope, *q.Setup) || w.index.Spec.Context != "kind-kind" {
			return w, fmt.Errorf("invalid fixture scope")
		}
		w.requests = req
	}
	return w, nil
}
func labelsOK(m object, p Plan, s Step) bool {
	l := child(m, "metadata", "labels")
	return l["spex/owned"] == "true" && l["spex/run-id"] == p.RunID && l["spex/scenario"] == p.Scenario && l["spex/operation-id"] == s.ID && l["spex/operation-type"] == s.Type
}
func equalJSON(a, b any) bool {
	x, e := json.Marshal(a)
	y, f := json.Marshal(b)
	return e == nil && f == nil && bytes.Equal(x, y)
}

type kube struct{ config, context string }

func (k kube) request(ctx context.Context, path string, body object) ([]byte, error) {
	args := []string{"--kubeconfig", k.config, "--context", k.context, "--request-timeout=15s"}
	var raw []byte
	if body == nil {
		args = append(args, "get", "--raw", path)
	} else {
		b, err := json.Marshal(body)
		if err != nil {
			return nil, err
		}
		raw = b
		args = append(args, "create", "--raw", path, "-f", "-")
	}
	cmd := exec.CommandContext(ctx, "kubectl", args...)
	cmd.WaitDelay = time.Second
	cmd.Stdin = bytes.NewReader(raw)
	pipe, err := cmd.StdoutPipe()
	if err != nil {
		return nil, err
	}
	if err = cmd.Start(); err != nil {
		return nil, err
	}
	const limit = 16 << 20
	b, err := io.ReadAll(io.LimitReader(pipe, limit+1))
	if err != nil || len(b) > limit {
		_ = cmd.Process.Kill()
		_ = cmd.Wait()
		return nil, fmt.Errorf("unreadable or oversized Kubernetes response")
	}
	if err = cmd.Wait(); err != nil {
		return nil, fmt.Errorf("kubectl %s: %w", path, err)
	}
	return b, nil
}
func (k kube) api(ctx context.Context, path string, body object) (object, error) {
	b, e := k.request(ctx, path, body)
	if e != nil {
		return nil, e
	}
	var m object
	if e = strict(b, &m); e != nil || m == nil {
		return nil, fmt.Errorf("invalid Kubernetes response for %s", path)
	}
	return m, nil
}
func (k kube) identity(ctx context.Context, ns string) (string, error) {
	m, e := k.api(ctx, "/api/v1/namespaces/"+ns, nil)
	if e != nil {
		return "", e
	}
	if meta(m, "name") != ns || meta(m, "uid") == "" || child(m, "status")["phase"] != "Active" {
		return "", fmt.Errorf("namespace %s unavailable", ns)
	}
	return meta(m, "uid"), nil
}
func (w work) collect(ctx context.Context, k kube, proof fixture, dir string) error {
	ns := w.index.Spec.Namespace
	cluster, e := k.identity(ctx, "kube-system")
	if e != nil {
		return e
	}
	current, e := k.identity(ctx, ns)
	if e != nil {
		return e
	}
	t := targetRecord{Fixture: proof, ClusterUID: cluster, NamespaceUID: current}
	if err := w.target(t); err != nil {
		return err
	}
	core := "/api/v1/namespaces/" + ns
	jobs := "/apis/batch/v1/namespaces/" + ns + "/jobs"
	cm := object{"apiVersion": "v1", "kind": "ConfigMap", "metadata": object{"name": w.inputName, "namespace": ns}, "immutable": true, "data": w.data}
	created, e := k.api(ctx, core+"/configmaps", cm)
	if e != nil {
		return e
	}
	t.InputUID = meta(created, "uid")
	if !w.inputs(created, t.InputUID) {
		return fmt.Errorf("input ConfigMap admission differed")
	}
	if e = retain(dir, "target.json", t); e != nil {
		return e
	}
	origin := time.Now()
	for i, job := range w.jobs {
		s := w.plan.Steps[i]
		step, e := w.dispatch(ctx, k, core, jobs, origin, job, i, t.InputUID)
		if e != nil {
			return fmt.Errorf("%s: %w", s.ID, e)
		}
		if e = retain(dir, recordName(i), step); e != nil {
			return e
		}
		if _, e = w.observation(i, t, step); e != nil {
			return e
		}
	}
	for ns, expected := range map[string]string{"kube-system": cluster, ns: current} {
		if uid, e := k.identity(ctx, ns); e != nil || uid != expected {
			return fmt.Errorf("cluster or namespace identity changed")
		}
	}
	return retain(dir, "complete.json", object{"digest": w.plan.Digest, "clusterUID": cluster, "namespaceUID": current, "steps": len(w.jobs)})
}
func (w work) inputs(m object, uid string) bool {
	return uid != "" && meta(m, "uid") == uid && meta(m, "name") == w.inputName && meta(m, "namespace") == w.index.Spec.Namespace && m["immutable"] == true && equalJSON(m["data"], w.data)
}
func (w work) dispatch(parent context.Context, k kube, core, jobs string, origin time.Time, job object, i int, inputUID string) (r stepRecord, err error) {
	s := w.plan.Steps[i]
	timeout, err := time.ParseDuration(str(s.Evidence, "timeout"))
	if err != nil || timeout <= 0 || timeout > time.Hour {
		return r, fmt.Errorf("invalid operation timeout")
	}
	ctx, cancel := context.WithTimeout(parent, timeout+60*time.Second)
	defer cancel()
	r.Digest = w.plan.Digest
	r.InputUID = inputUID
	r.StartNS = time.Since(origin).Nanoseconds()
	created, e := k.api(ctx, jobs, job)
	if e != nil {
		return r, e
	}
	name := meta(job, "name")
	r.JobUID = meta(created, "uid")
	if r.JobUID == "" || meta(created, "name") != name {
		return r, fmt.Errorf("job admission mismatch")
	}
	for {
		r.Job, err = k.api(ctx, jobs+"/"+name, nil)
		if err != nil {
			return r, err
		}
		if meta(r.Job, "uid") != r.JobUID {
			return r, fmt.Errorf("job replaced")
		}
		if terminal(r.Job) != "" {
			break
		}
		select {
		case <-ctx.Done():
			return r, ctx.Err()
		case <-time.After(300 * time.Millisecond):
		}
	}
	pods, e := k.api(ctx, core+"/pods?labelSelector="+url.QueryEscape("job-name="+name), nil)
	if e != nil {
		return r, e
	}
	r.Pod = only(pods, "items")
	r.PodUID = meta(r.Pod, "uid")
	status := only(child(r.Pod, "status"), "containerStatuses")
	r.ImageID = str(status, "imageID")
	pod := meta(r.Pod, "name")
	if !validName.MatchString(pod) || !w.bound(i, r) {
		return r, fmt.Errorf("ambiguous or inconsistent Job and Pod")
	}
	b, e := k.request(ctx, core+"/pods/"+pod+"/log?container=probe", nil)
	if e != nil {
		return r, e
	}
	r.Result, e = oneResult(b)
	if e != nil {
		return r, e
	}
	if s.Type == "redpanda.snapshotOffsets" {
		input, _ := s.Evidence["input"].(object)
		key := str(input, "offsetsConfigMap")
		if !validName.MatchString(key) {
			return r, fmt.Errorf("invalid offset name")
		}
		r.Offsets, err = k.api(ctx, core+"/configmaps/"+key, nil)
		if err != nil {
			return r, err
		}
	}
	r.EndNS = time.Since(origin).Nanoseconds()
	m, e := k.api(ctx, core+"/configmaps/"+w.inputName, nil)
	if e != nil || !w.inputs(m, inputUID) {
		return r, fmt.Errorf("operation input replaced")
	}
	return r, nil
}

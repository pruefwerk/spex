// Package evidence derives and enforces the supported native suite contracts.
package evidence

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"time"

	w "github.com/pruefwerk/spex/internal/workspace"
	"gopkg.in/yaml.v3"
)

// Persist only the source facts absent from the lowered operations. Never read a
// list of required gates from this file. It belongs to the trusted compilation.
type qualification struct {
	Setup      *seeds `json:"setup,omitempty"`
	Version    string `json:"version"`
	DeliveryMS int64  `json:"deliveryMs,omitempty"`
	PolicySHA  string `json:"policySHA256,omitempty"`
}

// Prepare reads the policy once so every scenario refers to the same revision.
func Prepare(suite w.ResolvedScenarioSuite) (qualification, error) {
	spec := suite.Suite.Spec
	q := qualification{Version: suite.Suite.APIVersion}
	if spec.DeliveryBudget != "" {
		d, err := time.ParseDuration(spec.DeliveryBudget)
		if err != nil || d <= 0 || d%time.Millisecond != 0 {
			return q, fmt.Errorf("deliveryBudget must be positive whole milliseconds")
		}
		q.DeliveryMS = d.Milliseconds()
	}
	if spec.PolicySource != "" {
		data, err := suite.PolicyBytes()
		if err != nil || len(data) == 0 {
			return q, fmt.Errorf("unavailable policy source %s", spec.PolicySource)
		}
		q.PolicySHA = hash(data)
	}
	return q, nil
}

// Compile scopes the facts to this operation graph. A policy edit must not
// invalidate an unrelated database or queue receipt.
func (q qualification) Compile(dir string) error {
	plan, err := derive(dir, q)
	if err != nil {
		return err
	}
	if plan.BudgetMS == 0 {
		q.DeliveryMS = 0
	}
	if !slices.Contains(plan.Gates, "loaded-policy-source/"+q.PolicySHA) {
		q.PolicySHA = ""
	}
	if err = retain(dir, "qualification.json", q); err != nil {
		return err
	}
	return retain(dir, "obligations.json", plan)
}

func target(context, ns string) (string, []string, error) {
	var env, isolation, release string
	var preflight []string
	switch {
	case strings.HasPrefix(context, "kind-") && len(context) > 5 && ns == "spex-test":
		env, isolation, release = "kind", "exclusive-cluster", "delete-owned-cluster"
		preflight = []string{"dedicated-kind-cluster-and-kubeconfig", "namespace-and-probe-rbac", "loaded-probe-images-and-bundles"}
	case strings.HasPrefix(context, "eks-") && len(context) > 4 && ns != "default" && ns != "":
		env, isolation, release = "aws", "leased-namespace", "release-lease-only"
		preflight = []string{"dedicated-kubeconfig-account-region-and-eks-cluster", "exclusive-unexpired-namespace-lease-and-rbac", "image-pins-and-registry-pull", "network-routes-and-tls-trust-from-probe", "isolated-data-and-cleanup-owner"}
	default:
		return "", nil, fmt.Errorf("unsupported qualification target %s/%s", context, ns)
	}
	gates := append([]string{"context/" + context, "isolation/" + isolation + "/" + ns, "release/" + release}, preflight...)
	return env, append(gates, "retain-operation-results-before-cleanup", "monotonic-run-timeline"), nil
}

func derive(dir string, q qualification) (p Plan, err error) {
	var index liveMap
	raw, err := os.ReadFile(filepath.Join(dir, "step-map.yaml"))
	if err != nil {
		return p, err
	}
	if err = yaml.Unmarshal(raw, &index); err != nil {
		return p, err
	}
	s, m := index.Spec, index.Metadata
	if q.Version != w.QualifiedSuite || w.ValidateLabelValue("run", m.Run) != nil || blank(m.Scenario) || len(s.Steps) == 0 {
		return p, fmt.Errorf("invalid qualified workspace")
	}
	p = Plan{APIVersion: "spex.plan.v1", RunID: m.Run, Scenario: m.Scenario}
	p.Environment, p.Gates, err = target(s.Context, s.Namespace)
	if err != nil {
		return p, err
	}
	var bindings []w.LoweredBinding
	seen := map[string]bool{}
	var flow connections
	policy := ""
	for _, item := range s.Steps {
		if !validName.MatchString(item.ID) || seen[item.ID] || len(item.Files) == 0 || !filepath.IsLocal(item.Files[0]) {
			return p, fmt.Errorf("invalid step %s", item.ID)
		}
		b, e := os.ReadFile(filepath.Join(dir, "rendered", "operations", item.ID+".operation.json"))
		if e != nil {
			return p, e
		}
		var op w.LoweredOperation
		if strict(b, &op) != nil || op.OperationID != item.ID || op.OperationType != item.Type || blank(op.Binding.Name) || blank(op.Provider) || !strings.HasPrefix(item.Type, op.Provider+".") || slices.ContainsFunc(op.DependsOn, func(id string) bool { return !seen[id] }) {
			return p, fmt.Errorf("invalid operation or dependency %s", item.ID)
		}
		seen[item.ID] = true
		role, claim, needs, e := classify(&p, op)
		if e != nil {
			return p, e
		}
		if !flow.accept(role, op, &p) {
			return p, fmt.Errorf("invalid evidence relationship at %s", item.ID)
		}
		if role == "ingress" {
			if q.DeliveryMS <= 0 {
				return p, fmt.Errorf("MQTT delivery requires a shared deliveryBudget")
			}
			p.BudgetMS = q.DeliveryMS
		}
		if role == "decision" && policy == "" {
			if len(q.PolicySHA) != 64 || strings.Trim(q.PolicySHA, "0123456789abcdef") != "" {
				return p, fmt.Errorf("policy decision requires policySource")
			}
			policy = q.PolicySHA
			p.Gates = append(p.Gates, "loaded-policy-source/"+policy)
		}
		job, e := os.ReadFile(filepath.Join(dir, item.Files[0]))
		if e != nil {
			return p, e
		}
		step := Step{
			ID: item.ID, Type: item.Type, Capability: role, Claim: claim,
			InputHash: hash(b), Requires: strings.Fields(needs),
			Evidence: object{
				"provider": op.Provider, "jobHash": hash(job), "timeout": op.Timeout,
				"input": op.With, "binding": op.Binding.Name, "dependsOn": op.DependsOn,
			},
		}
		for _, need := range step.Requires {
			gate := role + "/" + need
			if !slices.Contains(p.Gates, gate) {
				p.Gates = append(p.Gates, gate)
			}
		}
		p.Steps = append(p.Steps, step)
		bindings = append(bindings, op.Binding)
	}
	if !flow.closed() {
		return p, fmt.Errorf("incomplete delivery or retained-data observations")
	}
	scope, err := json.Marshal([]any{q.Version, s.Context, s.Namespace, bindings, p.BudgetMS, policy})
	if err != nil {
		return p, err
	}
	p.TargetHash = hash(scope)
	p.Digest, err = PlanDigest(p)
	return p, err
}

// Check the supported data relationships on rendered inputs, including during
// replay. No scenario, operation ID, binding alias or list position names a role.
type connections struct {
	snapshot                                        object
	publisher, device, corr, queue, queueCorr, seed string
	event, projection, consumed, archive, document  bool
}

func (c connections) closed() bool {
	return (c.snapshot == nil && c.publisher == "" || c.event && c.projection) &&
		(c.queue == "" || c.consumed) && c.archive == c.document
}
func (c *connections) accept(role string, op w.LoweredOperation, p *Plan) bool {
	x := op.With
	corr := str(x, "correlationId")
	switch role {
	case "ingress", "queue":
		if op.OperationType == "rabbitmq.expect" {
			if c.queue == "" || c.consumed || corr != c.queueCorr || !slices.Contains(op.DependsOn, c.queue) || !strings.Contains(str(x, "queue"), p.RunID) {
				return false
			}
			c.consumed = true
			return true
		}
		var payload object
		if json.Unmarshal([]byte(str(x, "payload")), &payload) != nil || payload["scenarioRunId"] != p.RunID || corr == "" || payload["correlationId"] != corr {
			return false
		}
		if role == "queue" {
			if c.queue != "" || !strings.Contains(str(x, "routingKey"), p.RunID) {
				return false
			}
			c.queue, c.queueCorr = op.OperationID, corr
		} else {
			if c.snapshot == nil || c.publisher != "" || str(payload, "deviceId") == "" {
				return false
			}
			c.publisher, c.device, c.corr = op.OperationID, str(payload, "deviceId"), corr
		}
	case "events", "projection":
		if op.OperationType == "redpanda.snapshotOffsets" {
			if len(p.Steps) != 0 || x["runId"] != p.RunID || str(x, "offsetsConfigMap") == "" || len(entries(x, "topics")) == 0 {
				return false
			}
			c.snapshot = x
			return true
		}
		if c.publisher == "" || !slices.Contains(op.DependsOn, c.publisher) {
			return false
		}
		base := "$."
		if role == "events" {
			if c.event || str(x, "topic") == "" || x["runId"] != p.RunID || x["fromBeginning"] != false || corr != c.corr || x["offsetsConfigMap"] != c.snapshot["offsetsConfigMap"] || !slices.Contains(entries(c.snapshot, "topics"), x["topic"]) {
				return false
			}
			c.event = true
		} else {
			v := child(x, "variables")
			if !c.event || c.projection || v["correlationId"] != c.corr || v["deviceId"] != c.device || v["scenarioRunId"] != p.RunID {
				return false
			}
			base = "$.data.latestDeviceReading."
			c.projection = true
		}
		if !matches(x, base+"deviceId", c.device) {
			return false
		}
		return slices.ContainsFunc(entries(x, "match"), func(v any) bool { m, _ := v.(object); return m["path"] == base+"value" && str(m, "equalsNumber") != "" })
	case "archive", "documents":
		if corr == "" || c.seed != "" && c.seed != corr {
			return false
		}
		c.seed = corr
		if role == "archive" {
			c.archive = true
		} else {
			c.document = true
		}
	}
	return true
}

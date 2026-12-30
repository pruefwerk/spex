package evidence

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"strings"
)

// Plan binds the obligations to one scenario instance and one environment.
type Plan struct {
	APIVersion  string   `json:"apiVersion"`
	Environment string   `json:"environment"`
	TargetHash  string   `json:"targetHash"`
	RunID       string   `json:"runId"`
	Scenario    string   `json:"scenario"`
	Digest      string   `json:"digest"`
	BudgetMS    int64    `json:"budgetMs"`
	Gates       []string `json:"gates"`
	Steps       []Step   `json:"steps"`
}

type Step struct {
	ID         string         `json:"id"`
	Type       string         `json:"type"`
	Capability string         `json:"capability"`
	Claim      string         `json:"claim"`
	InputHash  string         `json:"inputHash"`
	Requires   []string       `json:"requires"`
	Evidence   map[string]any `json:"evidence"`
}

// Receipt is an assertion by a trusted collector. References are opaque.
type Receipt struct {
	APIVersion  string        `json:"apiVersion"`
	Environment string        `json:"environment"`
	RunID       string        `json:"runId"`
	Scenario    string        `json:"scenario"`
	Digest      string        `json:"digest"`
	Gates       []Gate        `json:"gates"`
	Steps       []Observation `json:"steps"`
}

type Gate struct {
	ID  string `json:"id"`
	Ref string `json:"ref"`
}

type Observation struct {
	ID        string    `json:"id"`
	Type      string    `json:"type"`
	InputHash string    `json:"inputHash"`
	Status    string    `json:"status"`
	Ref       string    `json:"ref"`
	StartMS   *int64    `json:"startMs"`
	EndMS     *int64    `json:"endMs"`
	Envelope  Envelope  `json:"envelope"`
	Snapshot  *Snapshot `json:"snapshot,omitempty"`
}

type Verdict struct {
	Status string `json:"status"`
	Reason string `json:"reason"`
}

// PlanDigest orders nested object keys uniformly for structs and decoded maps.
func PlanDigest(p Plan) (string, error) {
	p.Digest = ""
	raw, err := json.Marshal(p)
	if err != nil {
		return "", err
	}
	var doc any
	decoder := json.NewDecoder(bytes.NewReader(raw))
	decoder.UseNumber()
	if err := decoder.Decode(&doc); err != nil {
		return "", err
	}
	canonical, err := json.Marshal(doc)
	if err != nil {
		return "", err
	}
	hash := sha256.Sum256(canonical)
	return hex.EncodeToString(hash[:]), nil
}

func blank(s string) bool { return strings.TrimSpace(s) == "" }

// Evaluate accepts only complete serial traces. Missing evidence takes precedence
// over any partial observation, including a mismatch in an incomplete trace.
func Evaluate(p Plan, r Receipt) Verdict {
	unknown := func(why string) Verdict { return Verdict{"inconclusive", why} }
	digest, err := PlanDigest(p)
	if err != nil || digest != p.Digest || p.APIVersion != "spex.plan.v1" ||
		blank(p.RunID) || blank(p.Scenario) || blank(p.Environment) || blank(p.TargetHash) || p.BudgetMS < 0 {
		return unknown("invalid plan or digest")
	}
	if r.APIVersion != "spex.receipt.v1" || r.Environment != p.Environment ||
		r.RunID != p.RunID || r.Scenario != p.Scenario || r.Digest != digest {
		return unknown("receipt does not identify this plan and run")
	}
	if len(p.Gates) == 0 || len(p.Gates) != len(r.Gates) {
		return unknown("incomplete or unexpected gate set")
	}
	required := make(map[string]bool)
	for _, id := range p.Gates {
		if blank(id) || required[id] {
			return unknown("invalid gate set")
		}
		required[id] = true
	}
	for _, g := range r.Gates {
		if !required[g.ID] || blank(g.Ref) {
			return unknown("unverified or unexpected gate " + g.ID)
		}
		delete(required, g.ID)
	}
	if len(p.Steps) == 0 || len(p.Steps) != len(r.Steps) {
		return unknown("incomplete or unexpected step sequence")
	}
	seen := make(map[string]bool)
	first, end := int64(-1), int64(0)
	var mismatch string
	var baseline *Snapshot
	for i, s := range p.Steps {
		o := r.Steps[i]
		if blank(s.ID) || seen[s.ID] || blank(s.Type) || blank(s.Capability) || blank(s.Claim) || blank(s.InputHash) ||
			o.ID != s.ID || o.Type != s.Type || o.InputHash != s.InputHash || blank(o.Ref) {
			return unknown("unverified step or wrong order at " + s.ID)
		}
		seen[s.ID] = true
		if o.StartMS == nil || o.EndMS == nil || *o.StartMS < end || *o.EndMS < *o.StartMS {
			return unknown("missing or inconsistent time at " + s.ID)
		}
		if first < 0 && s.Type != "redpanda.snapshotOffsets" {
			first = *o.StartMS
		}
		end = *o.EndMS
		e := o.Envelope
		if e.OperationID != s.ID || e.OperationType != s.Type || blank(e.Provider) || e.Provider != s.Evidence["provider"] || e.Result == nil || (o.Snapshot != nil && s.Type != "redpanda.snapshotOffsets") {
			return unknown("missing or inconsistent probe envelope at " + s.ID)
		}
		switch o.Status {
		case "passed":
			if e.Status != "passed" || !supports(s, e.Result, o.Snapshot, baseline, p.RunID) {
				return unknown("insufficient or contradictory probe result at " + s.ID)
			}
			if o.Snapshot != nil {
				baseline = o.Snapshot
			}
		case "mismatch":
			if e.Status != "failed" {
				return unknown("missing probe failure at " + s.ID)
			}
			if mismatch == "" {
				mismatch = s.ID
			}
		default:
			return unknown("missing or unavailable observation at " + s.ID)
		}
	}
	if first < 0 {
		return unknown("no behavior observed")
	}
	if mismatch != "" {
		return Verdict{"failed", "explicit mismatch at " + mismatch}
	}
	if p.BudgetMS > 0 && end-first > p.BudgetMS {
		return Verdict{"failed", "observation budget exceeded"}
	}
	return Verdict{"passed", "all required observations attested"}
}

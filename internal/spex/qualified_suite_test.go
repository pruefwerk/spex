package spex

import (
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/pruefwerk/spex/internal/evidence"
)

func TestQualifiedSuiteCompileAndRunGuards(t *testing.T) {
	root := repoRoot(t)
	project := filepath.Join(root, "examples", "qualification")
	suite := filepath.Join(project, "derived", "kind-suite.yaml")
	out := filepath.Join(t.TempDir(), "compiled")
	if err := Run([]string{"suite", "validate", "--suite", suite}, io.Discard, io.Discard); err != nil {
		t.Fatal(err)
	}
	args := []string{"suite", "compile", "--suite", suite, "--out", out,
		"--repo-root", root, "--run-id", "qualified", "--fixture-inputs", filepath.Join(project, "givens.json")}
	if err := Run(args, io.Discard, io.Discard); err != nil {
		t.Fatal(err)
	}

	// Nine sources expand into ten executions, including both MQTT examples.
	var provision struct {
		Plans map[string]string `json:"plans"`
	}
	if err := json.Unmarshal([]byte(readTestFile(t, filepath.Join(out, "provision.json"))), &provision); err != nil {
		t.Fatal(err)
	}
	var jobs, gates, deadlines int
	for name, digest := range provision.Plans {
		dir := filepath.Join(out, name)
		var plan evidence.Plan
		if err := json.Unmarshal([]byte(readTestFile(t, filepath.Join(dir, "obligations.json"))), &plan); err != nil {
			t.Fatal(err)
		}
		if computed, err := evidence.PlanDigest(plan); err != nil || computed != digest || plan.Digest != digest {
			t.Fatalf("%s: provision and obligations disagree, digest %q, error %v", name, computed, err)
		}
		files, err := filepath.Glob(filepath.Join(dir, "kuttl", "*", "*-op-*.yaml"))
		if err != nil || len(files) == 0 || len(files) != len(plan.Steps) {
			t.Fatalf("%s: %d Jobs for %d steps, error %v", name, len(files), len(plan.Steps), err)
		}
		jobs += len(files)
		gates += len(plan.Gates)
		if plan.BudgetMS == 60_000 {
			deadlines++
		}
	}
	if len(provision.Plans) != 10 || jobs != 19 || gates != 117 || deadlines != 2 {
		t.Fatalf("got %d plans, %d Jobs, %d mandatory gates, %d delivery deadlines", len(provision.Plans), jobs, gates, deadlines)
	}

	// Both legacy execution paths must refuse before invoking an external command.
	for _, args := range [][]string{
		{"suite", "run", "--suite", suite, "--out", filepath.Join(t.TempDir(), "run")},
		{"run", "--workspace", filepath.Join(out, "redis-cache-value")},
	} {
		err := Run(append(args, "--command", filepath.Join(t.TempDir(), "unused")), io.Discard, io.Discard)
		if err == nil || !strings.Contains(err.Error(), "evidence collect") {
			t.Fatalf("%v: expected evidence requirement, got %v", args, err)
		}
	}
}

func TestQualifiedSuiteFailedFixturePlanningPreservesOutput(t *testing.T) {
	parent := t.TempDir()
	project := filepath.Join(repoRoot(t), "examples", "qualification")
	out := filepath.Join(parent, "compiled")
	if err := os.Mkdir(out, 0700); err != nil {
		t.Fatal(err)
	}
	marker := filepath.Join(out, "previous")
	if err := os.WriteFile(marker, []byte("keep"), 0600); err != nil {
		t.Fatal(err)
	}
	err := Run([]string{"suite", "compile", "--suite", filepath.Join(project, "derived", "kind-suite.yaml"),
		"--out", out, "--fixture-inputs", filepath.Join(parent, "missing.json")}, io.Discard, io.Discard)
	if err == nil || !strings.Contains(err.Error(), "fixture planning") {
		t.Fatalf("expected failed fixture planning, got %v", err)
	}
	if readTestFile(t, marker) != "keep" {
		t.Fatal("previous output changed")
	}
	for _, dir := range []string{parent, out} {
		if entries, err := os.ReadDir(dir); err != nil || len(entries) != 1 {
			t.Fatalf("partial compilation in %s: %v, error %v", dir, entries, err)
		}
	}
}

func TestQualifiedSuiteKeepsLegacyCompilationSeparate(t *testing.T) {
	suite := filepath.Join(repoRoot(t), "examples", "suites", "redis-builtin-bundle.example.yaml")
	out := filepath.Join(t.TempDir(), "compiled")
	args := []string{"suite", "compile", "--suite", suite, "--out", out}
	if err := Run(args, io.Discard, io.Discard); err != nil {
		t.Fatal(err)
	}
	dir := filepath.Join(out, "redis-cache-value")
	readTestFile(t, filepath.Join(dir, "step-map.yaml"))
	if _, err := os.Stat(filepath.Join(dir, "obligations.json")); !os.IsNotExist(err) {
		t.Fatalf("legacy suite unexpectedly qualified: %v", err)
	}
	err := Run(append(args, "--fixture-inputs", "unused.json"), io.Discard, io.Discard)
	if err == nil || !strings.Contains(err.Error(), "requires a qualified suite") {
		t.Fatalf("legacy suite accepted fixture planning: %v", err)
	}
}

func TestQualifiedSuiteFieldsRequireVersion(t *testing.T) {
	original := filepath.Join(repoRoot(t), "examples", "qualification", "derived", "kind-suite.yaml")
	downgraded := strings.Replace(readTestFile(t, original), "spex.suite.v0.2", "spex.suite.v0.1", 1)
	suite := filepath.Join(t.TempDir(), "suite.yaml")
	if err := os.WriteFile(suite, []byte(downgraded), 0600); err != nil {
		t.Fatal(err)
	}
	err := Run([]string{"suite", "validate", "--suite", suite}, io.Discard, io.Discard)
	if err == nil || !strings.Contains(err.Error(), "qualification fields require spex.suite.v0.2") {
		t.Fatalf("expected a version error before resolving the suite, got %v", err)
	}
}

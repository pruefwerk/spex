# Qualify nine scenarios on Kind

This example uses the Spex compiler and a disposable Python runner. The runner
starts services on the host. Kubernetes runs the probe Jobs. The example covers
MQTT ingestion through Kafka and GraphQL, retained Kafka and MongoDB data,
custom echo, Redis, PostgreSQL, InfluxDB, RabbitMQ, Temporal and OPA.

The [suite](derived/kind-suite.yaml) opts in to `spex.suite.v0.2`. The two
Gherkin rows produce ten executions in total. The [binding](fixture/kind-defaults.yaml)
uses reserved placeholder endpoints. The runner fills them in a private copy
and binds the exact completed Temporal execution. The [seed facts](givens.json)
are independent of the assertions. The OPA case uses the [policy](purchasing.rego).
Use only trusted suites, manifests and fixture inputs.

## Inspect without a cluster

Use the Go version from the repository, Python 3.12 and GNU Make. Run the
following from the repository root. Each output directory must be new.

```sh
cd examples/qualification
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install -r fixture/requirements.txt
make plan
cat work/planned/schedule.json
make test
```

The Python tests can exercise PostgreSQL with `PG_BIN` set to the absolute
directory containing the server executables. Without it or the optional
`pgserver` Python distribution, the standalone PostgreSQL test skips.

To invoke the native compiler directly from the same directory, run

```sh
bin/spex suite validate --suite derived/kind-suite.yaml
bin/spex suite compile --suite derived/kind-suite.yaml --fixture-inputs givens.json \
  --repo-root ../.. --run-id inspect --out work/compiled
```

Each execution has an `obligations.json` containing the required checks,
a `qualification.json` describing setup and a `projections.json` describing
what can be checked locally. The suite also has a `provision.json` linking
the requests to the compiled plan digests. Legacy suites still use v0.1.
Qualified suites refuse the legacy `suite run` and workspace `run` paths.

The optional local path uses PostgreSQL and OPA as described in
[host dependencies](fixture/HOST.md). It discharges zero live gates.

```sh
python3 -B fixture/launch.py --local --out work/local
cat work/local/local.json
```

Local exit codes are 0 for agreement, 1 for a mismatch, 2 for an evaluation
error and 3 for no evaluable predicate. Check the report for the conditions
assumed and the live observations still required.

## Run on an exclusive disposable cluster

Install the [service dependencies](fixture/HOST.md) first. Use an isolated
Linux Docker host, an unprivileged user, Kind, kubectl and socat. The host
must be able to bind the private Docker gateway address. No cluster named
`kind` may already exist. Use a fresh checkout and a private working directory.
The launcher expects one node named `kind-control-plane`, context `kind-kind`
and an absent `spex-test` namespace. It checks the kube-system namespace UID
before provisioning. Never point it at a shared cluster.

Run in Bash from the example directory with the environment above active.

```bash
set -euo pipefail
umask 077
make images
export KUBECONFIG="$PWD/work/kubeconfig"
kind create cluster --name kind --image kindest/node:v1.33.1 --kubeconfig "$KUBECONFIG"
kind load image-archive --name kind work/probes.tar
bridge=$(docker inspect kind-control-plane --format '{{.NetworkSettings.Networks.kind.Gateway}}')
uid=$(kubectl --context kind-kind get ns kube-system -o jsonpath='{.metadata.uid}')
common=(--config "$KUBECONFIG" --images work/images.json --cluster-uid "$uid" --address "$bridge")
python3 -B fixture/launch.py "${common[@]}" --out work/live
```

The image builder uses the current checkout and writes a Docker-load archive
and expected image IDs. It does not publish images. The fixture verifies the
recorded Pod image IDs and node before allowing retirement. The test owner
needs permissions for namespace and quota management, RBAC setup, service
account checks, Secrets, Jobs, Pods and ConfigMaps. The probes keep their
existing service account.

Each execution runs the original Jobs. After the native verifier reconstructs
the receipt, the runner compares the exact object inventory, checks owners
and uses UID preconditions for deletion. It retains shared Secrets until the
last consuming wave. A missing record, unexpected object, inconclusive result
or failure to reconcile quota usage stops the suite. This protocol assumes
exclusive namespace ownership. It cannot atomically delete several resources.

Inspect the overall exit code, all execution verdicts, `retirement.json` and
`released.json` together. A partial set of passing receipts cannot qualify
the suite. An explicit mismatch may produce a complete receipt and still fail
the run. To replay a retained execution without a cluster, run

```sh
bin/spex evidence verify --plan work/live/managed/redis-cache-value/obligations.json \
  --out work/live/managed-results/redis-cache-value
```

Replay compares retained observations with a trusted plan. It establishes no
fresh facts about a later deployment. The trusted fixture supplies setup
assertions. The demo GraphQL handler checks bearer presence only, and the echo
probe checks invocation only. The ingestor and GraphQL consumer share a
process and communicate through Kafka. This suite does not test their
independent survival.

### Optional controls

These commands reuse the same dedicated cluster and create separate namespaces
in sequence. They include a quota overflow, two wrong expectations, a faulty
policy and a Redis write between setup and collection. The test harness checks
the specific failure reasons and requires successful cleanup.

```bash
python3 -B tests/admission.py --cluster-uid "$uid" --out work/admission.json
for stage in full controls policy drift; do
  python3 -B tests/trial.py "$stage" "work/trials/$stage" "${common[@]}"
done
```

After inspection, remove only the disposable cluster created above. On
interruption, first check its identity and retain any needed evidence.
The working directory can contain credentials. Keep it private.

```bash
test "$(kubectl --context kind-kind get ns kube-system -o jsonpath='{.metadata.uid}')" = "$uid"
kind delete cluster --name kind
```

## Capacity and tradeoffs

The default scheduler minimizes peak endpoint weight, then the total weight
of active endpoints across Jobs, then waves. `--minimize-waves` swaps the last
two priorities. The plan uses nine waves, 19 Jobs and 117 gates. The 87 setup
assertions are part of those gates. Both MQTT rows retain their 60-second
post-snapshot deadlines.

The runner derives capacity from the largest whole execution, one Pod per
Job, input and offset ConfigMaps, the system CA and the union of live Secret
references. This profile supports one probe container per Job and Secret
references in environment variables. Any additional resource mechanism needs
its own lifetime and evidence rules.

In a paired experiment with the same nine sources and pinned probe images,
retaining objects until suite end peaked at 55 Jobs, Pods, application
ConfigMaps and Secrets combined. Early release reduced that peak to 12, plus
one ResourceQuota. Both versions created all 55 work objects. The measured
times were 339.9 and 379.7 seconds respectively on an emulated Kind node.
The baseline already collected sequentially. This reduces simultaneous API
objects. It does not establish lower CPU, RAM or hosting cost. These figures
describe the original experiment. Images built from this checkout can have
different digests.

`--changed-from` is an optional development filter over previously compiled
inputs. It cannot detect service or environment drift. Leave it unset when
qualifying the full suite.

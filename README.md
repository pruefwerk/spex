# spex

A test sends a message. A moment later, the API returns the expected value. Did the test pass?

Yesterday’s run sent the same value. How do I know which message the API is showing me? And if today’s message never arrived, where do I start looking?

I built spex because I wanted to describe what an application should do without having to write the infrastructure code for every test. I also wanted to see exactly what would run in Kubernetes. spex compiles Gherkin features or YAML scenarios into a [KUTTL](https://kuttl.dev/) workspace. You can inspect the generated files before running a single probe.

![spex architecture](assets/spex_architecture.png)

## Follow one reading

This is the [feature file](https://github.com/pruefwerk/spex-testbench/blob/90d95680c90fc92aa91212a3a90080aaf4045d03/features/mqtt-ingestion.feature) from [spex-testbench](https://github.com/pruefwerk/spex-testbench). The testbench is a separate repository containing the scenario, the application fixtures and the CI workflow.

```gherkin
@smoke @mqtt
Feature: MQTT ingestion

  @graphql
  Scenario: MQTT reading reaches Redpanda and GraphQL
    Given tenant "tenant-demo"
    And device "device-demo-1"
    When device "device-demo-1" publishes energy reading 42.5 as "reading-1"
    Then Redpanda contains reading "reading-1" with value 42.5
    And GraphQL returns reading "reading-1" for device "device-demo-1" with value 42.5
```

The scenario has one publish step and checks the reading in two places. In the local Kind environment, a bridge forwards MQTT messages to Redpanda. The same [fixture service](https://github.com/pruefwerk/spex-testbench/blob/90d95680c90fc92aa91212a3a90080aaf4045d03/integration/graphql-service/server.mjs) consumes those records, stores them in MongoDB and serves the query.

```mermaid
flowchart TD
    P["MQTT publish probe"]
    M["EMQX"]
    B["Telemetry bridge"]
    R["Redpanda"]
    C["GraphQL fixture"]
    D["MongoDB"]
    A["Redpanda probe"]
    Q["GraphQL probe"]
    P -->|"Publish 42.5 kWh"| M
    M -->|"MQTT"| B
    B -->|"Write record"| R
    R -->|"Read from saved offsets"| A
    R -->|"Consume record"| C
    C -->|"Store and look up reading"| D
    Q -->|"Query by run, reading and device"| C
```

The name `reading-1` identifies the reading within a scenario. It gets reused every time the feature runs. The [step catalog](https://github.com/pruefwerk/spex-testbench/blob/90d95680c90fc92aa91212a3a90080aaf4045d03/catalogs/telemetry-steps.yaml) puts a run ID in the payload as well. Both checks match the run ID, the correlation ID and the numeric value. The [GraphQL query](https://github.com/pruefwerk/spex-testbench/blob/90d95680c90fc92aa91212a3a90080aaf4045d03/catalogs/queries/latest-device-reading.graphql) also supplies the device ID.

I keep the Redpanda check because it changes how I investigate a failure. If the record is there and the API still returns nothing, I can start with the consumer, the database write and the lookup key. Without that check, I’d still be wondering whether the bridge saw the message.

## Compile it without a cluster

From the root of a spex checkout, build the CLI with the Go toolchain specified in [go.mod](go.mod). The commands below use a temporary directory for the binary and the testbench checkout. They need Git and access to the Go modules and GitHub.

```sh
work=$(mktemp -d)
go build -o "$work/spex" ./cmd/spex
git clone https://github.com/pruefwerk/spex-testbench.git "$work/testbench"
cd "$work/testbench"
git checkout --detach 90d95680c90fc92aa91212a3a90080aaf4045d03

../spex suite validate --suite suite-kind.yaml
../spex suite explain --suite suite-kind.yaml
../spex suite compile --suite suite-kind.yaml --out .spex/inspect
find .spex/inspect -name execution-plan.yaml -print -exec cat {} \;
```

If you already have a compatible `spex` on your path, run the three `../spex` commands and the `find` command in the testbench checkout with `spex` in place of `../spex`.

### Three operations, four probes

The extra probe comes **before** the publish. The [workspace generator](internal/workspace/generate.go) sees a `redpanda.contains` check that doesn’t request a scan from the beginning. It inserts a step to record the topic offsets. That gives the check a starting point, even when the topic already contains messages.

For this Kind profile, the [suite](https://github.com/pruefwerk/spex-testbench/blob/90d95680c90fc92aa91212a3a90080aaf4045d03/suite-kind.yaml) includes cleanup, integration setup and static configuration before the probes. Here’s the expected sequence from the generator in this checkout.

| Step | Operation ID | Purpose |
| --- | --- | --- |
| 03 | `redpanda-snapshot-offsets` | Record where to start reading `ingestion.normalized-readings`. |
| 04 | `publish-reading-1` | Publish the energy reading to EMQX. |
| 05 | `assert-redpanda-reading-1` | Look for the matching record from the saved offsets. |
| 06 | `assert-graphql-reading-1` | Query the fixture for this run, reading and device. |

Offsets limit how far back the probe reads. The run ID distinguishes our message from other messages arriving after the snapshot. Neither tells us how many copies were delivered.

Open `step-map.yaml` in the generated scenario directory. Find `publish-reading-1` and follow it to `04-op-publish-reading-1.yaml` and `04-assert.yaml`. The first file defines a Kubernetes Job. The second tells KUTTL how to check it. The probe inside the Job does the protocol work.

## What changes between environments

```mermaid
flowchart TD
    F["Feature and step catalog"]
    T["Binding and integration profile"]
    C["spex compiler"]
    W["Generated KUTTL workspace"]
    K["KUTTL"]
    J["Kubernetes probe Jobs"]
    S["spex runner"]
    R["Reports and logs"]
    F -->|"Steps and checks"| C
    T -->|"Target and setup"| C
    C -->|"Write files"| W
    W -->|"Run the steps"| K
    K -->|"Create and check Jobs"| J
    S -->|"Start KUTTL"| K
    J -->|"Collect results"| S
    S -->|"Write evidence"| R
```

I wanted to be able to move the test to another cluster without rewriting the feature. The [Kind suite](https://github.com/pruefwerk/spex-testbench/blob/90d95680c90fc92aa91212a3a90080aaf4045d03/suite-kind.yaml) and the [remote suite](https://github.com/pruefwerk/spex-testbench/blob/90d95680c90fc92aa91212a3a90080aaf4045d03/suite-remote-cluster.yaml) both select `features/**/*.feature` and the same step catalog. Two other files tell spex where and how to run it.

| File | What it controls |
| --- | --- |
| [Target binding](https://github.com/pruefwerk/spex-testbench/blob/90d95680c90fc92aa91212a3a90080aaf4045d03/bindings/kind.yaml) | Cluster context, namespace, probe image, endpoints, parameter overrides and secret references. |
| [Integration profile](https://github.com/pruefwerk/spex-testbench/blob/90d95680c90fc92aa91212a3a90080aaf4045d03/integration/kind-profile.yaml) | Kind startup, image builds and the Helm releases that install the fixtures. |

There’s a small detail worth checking in the generated payload. The feature says `tenant-demo`, but the Kind binding sets `tenantId` to `tenant-kind`. The catalog uses `${param.tenantId}` for the tenant and captures the device directly from the publish step. That makes the expected topic `telemetry/tenant-kind/device-demo-1/readings`. A parameter override only affects places that use that parameter.

## Run the testbench

For a live run, follow the [local setup](https://github.com/pruefwerk/spex-testbench/blob/90d95680c90fc92aa91212a3a90080aaf4045d03/README.md#local-execution) and [CI workflow](https://github.com/pruefwerk/spex-testbench/blob/90d95680c90fc92aa91212a3a90080aaf4045d03/.github/workflows/spex.yaml) in the testbench. Its CI pins **spex v0.1.0-rc.2**. The compilation walkthrough above uses this repository’s source. Generated details can differ between versions.

Use a matching CLI and probe for the live run. The [probe image](https://github.com/pruefwerk/spex-testbench/blob/90d95680c90fc92aa91212a3a90080aaf4045d03/integration/probe/Dockerfile) copies `.spex/bin/spex-probe` into a Debian container, so that binary must run on Linux and match the container architecture. On macOS, the CLI runs on the Mac and the probe runs in the Linux container.

With Docker running, Kind, kubectl, KUTTL and Helm installed, and the testbench binaries and local fixture credentials in place, run from the testbench root:

```sh
make validate SPEX=.spex/bin/spex
.spex/bin/spex suite run --suite suite-kind.yaml --out .spex/generated/kind
```

This creates a cluster and installs the fixtures. The [remote binding](https://github.com/pruefwerk/spex-testbench/blob/90d95680c90fc92aa91212a3a90080aaf4045d03/bindings/remote-cluster.yaml) is an example for an existing cluster. Review its context, endpoints, image and secret references before using it.

### Reading a failed run

| Observation | Where I’d look first |
| --- | --- |
| The publish Job failed. | Its pod logs, the broker address and the MQTT credentials. |
| Publishing succeeded, but the Redpanda check timed out. | The [bridge subscription](https://github.com/pruefwerk/spex-testbench/blob/90d95680c90fc92aa91212a3a90080aaf4045d03/integration/charts/telemetry-bridge/values.yaml), destination topic and identifiers in the message. |
| Redpanda matched, but the GraphQL check timed out. | The consumer logs, the MongoDB record and the three lookup variables. |
| The expected scenario has no final report. | The suite exit status, setup steps and KUTTL artifacts. A missing report alone says nothing about the reading. |

For the current CLI, `spex reports summarize --out .spex/generated/kind --format text` summarises the workspaces it finds. Keep the exit status of `suite run` in CI. A summary can’t count scenarios that never produced a workspace. See [reports and diagnostics](docs/reporting-and-diagnostics.md).

A passing test has a deliberate limit. The fixture looks up the supplied variables and returns a GraphQL-shaped response. It doesn’t parse the query or validate a schema. The scenario checks that this reading reached the broker and became queryable through the fixture. It leaves schema compatibility and duplicate delivery to other tests.

## Start a scenario repository

With the current CLI on your path, the following commands create a small example and show which inputs it needs.

```sh
spex init scenario-repo --dir acceptance-tests
cd acceptance-tests
spex suite validate --suite suite.yaml
spex suite plan --suite suite.yaml
spex suite explain --suite suite.yaml
spex suite compile --suite suite.yaml
```

The [scenario repository guide](docs/scenario-repository-guide.md) covers shared catalogs, external references and the division of work between test authors and platform teams. Keep generated workspaces, credentials and run artifacts out of version control.

## Qualify an isolated Kind deployment

The [qualification example](examples/qualification/README.md) opts in to
`spex.suite.v0.2`. It compiles mandatory checks for nine scenarios, runs the
original probe Jobs and replays each receipt before releasing its Kubernetes
objects. The example includes a cluster-free plan and a separate local check.
Only the live path qualifies a deployment.

## Further reading

| Task | Documentation |
| --- | --- |
| Prepare credentials for a scenario or add HTTP checks | [Before-scenario hooks](docs/scenario-hooks.md) · [HTTP bundle](bundles/http/README.md) |
| Control which tests run and how they share capacity | [Host-managed execution](docs/host-managed-execution.md) · [Scheduling](docs/scheduling.md) |
| Run your own test infrastructure | [Configured runtime host](docs/configured-runtime-host.md) · [Host SDK](docs/runtime-host-sdk.md) · [Lifecycle](docs/runtime-lifecycle.md) |
| Manage local clusters and tools | [Owned Kind clusters](docs/owned-kind.md) · [Runtime helpers](docs/runtime-support.md) |

The [extended command and configuration examples](https://github.com/pruefwerk/spex/blob/019aae2000227ed64fc8c529dfd95e9962422fbf/README.md#commands) cover bundle pinning, provider operations, secret references and CI options for the linked revision.

**Status: production candidate.** For a controlled pilot, review the [production readiness checks](docs/production-readiness.md) and run the [live proof](docs/live-proof.md) in the target environment. The testbench demonstrates one application path. It doesn’t qualify a deployment.

## License

spex is source-available under the Internal Business Source Available License 1.0.

The public license allows internal business use, including internal development, testing, CI/CD validation, QA, staging, proof-of-concept work, and internal production use, subject to the full terms in `LICENSE`.

It does not allow commercial redistribution, resale, external hosted or managed offerings, embedding spex in a third-party product or service, making spex available to third parties, or AI training use without a separate commercial license.

You may use generated scenarios, KUTTL workspaces, reports, and other spex output for permitted internal business operations, as long as the output does not redistribute, expose, or provide spex itself as an external offering.

spex is provided as is. You are responsible for deciding whether it is suitable for your environment, validating generated workspaces before running them, and accepting the risk of any damage, data loss, outage, misconfiguration, or other consequence from using it. The full warranty disclaimer and liability limits are in `LICENSE`.

See [LICENSE](LICENSE), [COMMERCIAL.md](COMMERCIAL.md), [CONTRIBUTING.md](CONTRIBUTING.md), and [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).

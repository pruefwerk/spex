# Shared host services

These programs run the systems under test on loopback. The live runner must forward their selected ports to the Kind network and use those reachable endpoints in the generated binding. The launcher manages the separate service processes and creates a short-lived network path for the probe Pods.

Use a dedicated Linux account and a clean, disposable workspace for each experiment. Never point KEYCLOAK_HOME at a configured installation. The setup copies its contents into a temporary directory. Service data, credentials and ports are temporary. The supervisor sends probe credentials over a private process pipe. Service configuration can still contain secrets. Keep temporary directories private and exclude them from published archives.

## Dependencies

Recorded versions for the service processes and their dependencies follow. Install these binaries separately. Use absolute paths for PG_BIN, KAFKA_HOME and KEYCLOAK_HOME. Run as an unprivileged user with a writable, disk-backed temporary directory. The scripts use ephemeral ports, so keep the test network isolated.

| Component | Version | Preparation |
|---|---|---|
| Python | 3.12 | Install fixture/requirements.txt in a virtual environment |
| JDK and Keycloak | OpenJDK 21, Keycloak 26.0.7 | Set KEYCLOAK_HOME to a fresh extracted distribution containing bin/kc.sh |
| Temporal | CLI 1.5.1 with embedded server 1.29.1 and Python SDK 1.10.0 | Put temporal on PATH |
| MongoDB | Community Server 7.0.14 | Put mongod on PATH |
| InfluxDB | OSS 2.7.8 | Put influxd on PATH |
| RabbitMQ | 4.0.5 with Erlang 27 | Put erl, epmd and the upstream rabbitmq-server script on PATH. Use the script in the distribution's sbin directory so the current user owns the process. The management plugin is required |
| Go | 1.26.12 | Use the same toolchain as the Spex build |
| PostgreSQL | 16.2 | Export PG_BIN pointing at the server bin directory with initdb, postgres and psql. If unset, stores.py looks for the optional pgserver Python distribution. |
| Redis | 6.2.14 | Put redis-server on PATH |
| Open Policy Agent | 1.23.3 | Put opa on PATH. The launcher loads purchasing.rego from the package root. |
| MQTT | Mosquitto 2.0.21 | Put mosquitto and mosquitto_passwd on PATH |
| Apache Kafka | 3.9.0 | Export KAFKA_HOME pointing at the binary distribution with libs and config. Put java on PATH. |
| Cluster access | kubectl 1.33.1 and Kind 0.29.0 | Use the private Docker gateway with socat on the Docker host. The Kubernetes API is accessed from the host. |

Each group of endpoints with a common lifetime has one supervisor and private port forwards. Kafka spans two waves. Other groups can stop after a single wave, once the driver retains and replays all their receipts. The full suite uses twelve forwards over its lifetime and at most four together. The preparation includes a canary publication through the ingestor and projection. The application probes run later and can still fail if a service loses readiness.

## Lifecycle and assertions

Each supervisor starts its children in a separate temporary workspace. It checks TCP or log readiness followed by the applicable application checks. When the driver closes the private pipe the supervisor unwinds its cleanup stack in reverse order. A lost child terminates supervision. A hard kill of the supervisor can still require cleanup by the disposable host owner. The driver creates a private namespace after provisioning and requires all receipts before deleting that namespace with a UID precondition.

| System | Preparation | Remaining observation |
|---|---|---|
| MongoDB | Insert seed-1 and recover its generated document identity | Spex must match the document and stream seed |
| InfluxDB | Create dev/telemetry, write a point for reading-1 and record its timestamp | The Flux probe must find it in the last hour |
| RabbitMQ | Create an unused queue for each run, verify the route, no competing consumer and user permissions | The probes must publish and acknowledge the matching delivery |
| Temporal | Run and await an actual readings-42 workflow through the embedded server and SDK worker | Substitute the returned execution UUID in both request and oracle. Retain the HTTP response and compare workflow ID, run ID and completion status |
| Keycloak | Import a service-account client into a fresh dev realm and verify the client-credentials exchange | Spex obtains its own bearer token. The repository's demo GraphQL endpoint checks bearer presence only |
| Echo | Start an HTTP echo endpoint and compile the local custom.echo probe matching the bundle | The portfolio tests successful invocation only |
| PostgreSQL | Insert one row with the assigned run ID and confirm reader grants | The query must match the independent expected user and run ID |
| Redis | Write and read back a disposable cache value | The probe checks the scenario expectation |
| OPA | Compare the loaded Rego source digest with the compiled plan | The responses must have the expected HTTP status and Boolean values |
| MQTT and Kafka | Register the topics, verify retained history where requested and send an independent canary for streaming | Observe each actual reading after the offset snapshot and within its own deadline |

These temporary endpoints are unsuitable for production data.

## Local image builder

images.py cross-compiles three static Linux entrypoints for the Kind node architecture. It writes one Docker image archive with a writable temporary directory and a numeric non-root user in each image. The custom-probe image is built here from cmd/echo using the tag in the demo bundle. Its tag does not attest a published vendor image. The executable files and their archive are generated outputs. No image is pushed.

## Additional services in the complete comparison

The host also ran PostgreSQL 16.2 (PG_BIN pointing at the server binaries, or the pgserver 0.1.4 Python wheel), redis-server 6.2.14, OPA 1.23.3, Mosquitto 2.0.21 including mosquitto_passwd, OpenJDK 21 with the Apache Kafka 3.9.0 binary distribution under KAFKA_HOME, and the Spex demo ingestor and GraphQL process. Use kubectl matching the Kubernetes server. The live procedure in the example README uses socat.

Use a non-root account. Keep the fixture data and temporary files on a filesystem with capacity for database data and a copy of Keycloak. Set TMPDIR to a private, executable directory on that filesystem. Exclude the loopback host from HTTP proxies. The driver seeds a retained record, verifies it, starts the two demo loops in a single process, and publishes a unique unrelated canary. The canary proves startup connectivity only. The demo GraphQL handler checks for a bearer header. It does not validate the token with Keycloak.

The cluster address passed to the runner must be reachable privately from the probe Pods. Each live session binds its own endpoints and exact Temporal execution UUID. Keep port forwards and services alive until their last dependent receipt has been exported and checked. Credentials are generated at startup and passed in Kubernetes Secrets. No durable service or cluster is required for offline verification.

# JARVIS job executor

Hermes checks the caller’s project and session lineage, verifies the existing Systems assignment through the Kali work socket, and records the submission in `jobs.sqlite3`. `job_submit` returns the existing `accepted` response with a `job_state` of `queued`. Supply a UUID as `job_id` on the first submission if it may need to be retried. Reuse that UUID, command, and timeout on a retry.

The `jarvis-executor` container uses the same job registry and external audit database as Hermes. It runs as UID/GID 1000 on a read-only filesystem with networking disabled. Its writable mounts are the job and audit directories. It invokes the existing Kali work socket, which checks the Systems assignment again before running the command.

An exclusive lock on the shared job volume establishes the supervisor instance. The instance records its UUID and heartbeat in SQLite. An immediate transaction claims the oldest queued job only when the registry has capacity to run it. A dispatch timestamp and a unique external audit request ID protect each claim from duplicate dispatch. Job status reports submission, claim, dispatch, execution start, finish, and receipt fields when available.

The registry admits up to 32 queued jobs and retains up to 2,048 job records before returning `busy` on further submissions. It retains up to 32,000 bytes of command output per new receipt and clears the queued command from the live row on claim. Historical job and audit rows remain available through the additive schema migration. Supervisor logs include job IDs and states. Treat the private registry and existing Kali command history as sensitive, since they contain command inputs or results.

## Status and recovery

From `deploy/` on the host, check the supervisor, queue, and unresolved jobs.

```sh
docker compose ps jarvis-executor
docker compose exec -T jarvis-executor python -m jarvis_lab.executor status
```

In Hermes, use `job_status` and `job_list` to see activity in the current conversation. Workers see their own jobs. The parent session has read-only access to its conversation’s jobs.

Executor startup changes previous `running` claims to `unknown`. A missing receipt after dispatch also produces `unknown`. Either case blocks further asynchronous claims until an operator checks the existing Kali execution and audit records and confirms the command has stopped. The registry preserves the unknown outcome after recording reconciliation. Resolve any conflict before issuing another administrative command through the synchronous interface.

```sh
docker compose exec -T jarvis-executor python -m jarvis_lab.executor reconcile JOB_UUID \
  --confirm-stopped --reference INCIDENT_OR_AUDIT_REFERENCE
```

A graceful executor shutdown stops claiming jobs and lets an in-flight call finish during the 30-second grace period. A stopped client may leave the command running in Kali. Job status exposes the audit request ID for checking its receipt. Cancellation and live output streaming are outside this integration.

## Existing deployment upgrade

Validate Compose and build the executor image. Check that running asynchronous jobs, pending administrative audits, and active package maintenance have cleared. Quiesce Hermes admission before migrating the registry. Back up the job and audit databases with SQLite’s backup API while admission is stopped.

```sh
docker compose config --quiet
docker compose build jarvis-executor
docker compose stop hermes
docker compose up -d --no-deps --wait jarvis-executor
docker compose up -d --no-deps --wait hermes
```

Run the status command above after starting both services. On a new deployment, `start.sh` prepares the two storage directories and builds the executor along with the dashboard.

## Rollback

Drain the queue and reconcile any unknown jobs before returning to the thread-based plugin. Stop Hermes to quiesce admission, stop `jarvis-executor`, and restore the preceding release’s plugin and Compose configuration. Start only Hermes from that configuration.

```sh
docker compose stop hermes jarvis-executor
# Restore the previous release's plugin and Compose files.
docker compose up -d --no-deps --wait hermes
```

Keep the current SQLite databases and the Kali volume. The preceding plugin accepts the added registry columns. Restore a database backup only as a separate recovery decision, since restoring it replaces records made after that snapshot.

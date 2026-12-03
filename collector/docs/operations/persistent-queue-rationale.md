# Why the collectors use persistent queues

## Decision and scope

The node collector and gateway use the OpenTelemetry Collector's `sending_queue` with
the `file_storage` extension to buffer outbound requests. This is a local, bounded
delivery buffer, not the long-term telemetry store. ADX remains the configured data
plane, while Opik receives a separate trace stream.

The following is the operational rationale supported by the checked-in configuration;
this repository does not contain a separate architecture decision record explaining
the original choice.

## Important distinction: the queue does use an embedded database

"Disk rather than a database" means **no separate networked database service for the
buffer**. Collector 0.161.0's file-storage extension uses **bbolt**, an embedded
on-disk key/value database, to persist component state. It is not a plain text spool,
and it is not an analytical or shared application database.

## Why this fits the configured path

| Consideration | Local persistent exporter queue | Separate shared database used as a queue |
| --- | --- | --- |
| Integration | Built into the Collector exporter helper: configure `sending_queue.storage: file_storage`. Restart replay and retry use the Collector's existing mechanism. | Would require a supported integration or additional producer/consumer code, queue schema, claiming, retries, acknowledgement and cleanup. |
| Dependency during an outage | The collector can continue to enqueue while its downstream endpoint is unavailable, provided its local storage remains healthy and has capacity. | If the database or its network path is unavailable, it cannot accept new entries without another local buffer. |
| Operations and latency | No additional network service, database credentials, schema or round trip for each enqueue. Storage must still be provisioned, monitored, secured and recovered. | A database can centralize storage and management, but introduces service operations, network/authentication dependencies and workload contention. |
| Lifecycle | Bounded pending-export work is removed after successful delivery or abandoned on a permanent failure/retry exhaustion. It is not a queryable history or an audit archive. | A database can support longer retention, queries, access controls and custom workflows, but those properties require explicit design and operation. |
| Failure domain | The agent's queue belongs to one node; the gateway's default queue belongs to one replica's PVC. Neither is automatically a cross-node replicated queue. | A properly designed replicated service can provide a different failure domain, but replication and recovery guarantees depend on its actual configuration. |

The queue also separates short-term export buffering from the backend's ingestion
workload. The gateway's ADX and Opik exporters have separate queue configurations,
although their data shares the same replica PVC; they are **not** independent of a
shared disk failure.

## Trade-offs and limits

* Persistent queueing protects only requests that actually reach the queue. Receiver,
  batch and tail-sampling memory before it can still be lost.
* Capacity is bounded by the configured request count, available disk and retry
  behavior. A queue is not an unlimited outage buffer. The configured retry window is
  per send attempt sequence, not a promise that the whole backlog is retained for that
  duration.
* The node hostPath is not transferable to a replacement node. The gateway PVC helps
  across Pod recreation only if the original volume remains available and reattaches.
  Disabling gateway persistence changes the queue to `emptyDir`.
* `fsync` is not set in these configs and defaults to `false` in version 0.161.0.
  Enabling it is a durability/performance choice that requires measurement; it would
  not protect against lost disks, full queues or data that never reached the queue.
* Disk queues are not an exactly-once protocol. Retries after ambiguous
  acknowledgements can duplicate telemetry. Retention and deduplication at APIM, ADX
  and Opik are not established by this repository.
* Privacy processors run before the node queue, but their scope and pattern matching
  do not prove that every field is safe to persist. Apply appropriate access control,
  encryption and retention policies to the actual node disks and PVCs; their security
  properties are not defined here.

Both configs enable startup and rebound compaction to reclaim space after queue growth.
Compaction itself needs a writable directory and working storage. Review the
[rollout checks and hop-by-hop limits](persistence-and-data-loss.md) before relying on
the queue.

## When to reconsider

Revisit the design if requirements demand a durable cross-node buffer, longer outage
retention, replayable history, multiple independent consumers, or a formally measured
recovery objective beyond local disk and PVC capabilities. A replicated message
broker or a deliberately designed database-backed queue may be appropriate, but each
adds its own operational, security, capacity, acknowledgement and failure-handling
requirements. Select one against measured requirements rather than assuming it
automatically gives end-to-end exactly-once delivery.

## Sources

* [Node collector config](../../helm/gernas-otel-agent/files/agent-config.yaml) and
  [DaemonSet](../../helm/gernas-otel-agent/templates/daemonset.yaml).
* [Gateway collector config](../../helm/gernas-otel-gateway/files/collector-config.yaml)
  and [StatefulSet](../../helm/gernas-otel-gateway/templates/statefulset.yaml).
* [OpenTelemetry 0.161.0 exporter helper](https://github.com/open-telemetry/opentelemetry-collector/tree/v0.161.0/exporter/exporterhelper)
  and [file-storage extension](https://github.com/open-telemetry/opentelemetry-collector-contrib/tree/v0.161.0/extension/storage/filestorage).
* [OpenTelemetry Collector resiliency guidance](https://opentelemetry.io/docs/collector/resiliency/).

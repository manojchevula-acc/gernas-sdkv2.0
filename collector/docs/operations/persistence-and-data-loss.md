# Telemetry persistence and data loss

This describes the configuration in this repository, not a verified deployment or an
end-to-end delivery guarantee. The application SDK, APIM configuration, ADX service and
Opik service are outside this repository. Their buffering, retry, acknowledgement,
retention and recovery behavior must be confirmed with their owners.

Here, **application agent** means an instrumented application or AI agent using an OTel
SDK. **Node collector** means the `gernas-otel-agent` DaemonSet. The repository does not
define a further collector between the application agent and that node collector.

## Data-flow and persistence diagram

```text
H0  Application / AI agent + OTel SDK
    SDK buffering, sampling, retry and recovery: unknown; loss possible
       |
       | H1  OTLP/HTTP :4318; no local endpoint / rejection -> possible loss
       v
H2  Node collector: memory limiter -> privacy processors -> batch in RAM
    -> persistent exporter queue on NODE DISK (hostPath)
    Crash can lose RAM; disk queue stays on node and can be lost with it
       |
       | H3  OTLP/HTTP, gzip, to APIM; queue full / retry expiry -> possible loss
       |     Dev/UAT endpoints use HTTPS
       v
    APIM: buffering, acknowledgement and forwarding behavior unknown;
    no end-to-end durability guarantee established here
       |
       | H4  APIM -> gateway route/retry: unknown; loss or duplicates possible
       v
H5  Gateway: processing / trace sampling -> batch in RAM
    -> exporter queue(s) on the replica's PVC
    Crash can lose RAM; PVC queue depends on volume survival/reattachment
    Queue full, storage failure or retry expiry can lose telemetry
       |                                          |
       | H6a traces, metrics, logs; retries       | H6b traces; retries
       v                                          v
    ADX queued ingestion                       Opik OTLP/HTTP
    ingestion/retention not verified;          storage/retention not verified;
    loss remains possible                      loss remains possible
```

The gateway also accepts direct in-cluster OTLP/gRPC or OTLP/HTTP producers. Such
producers bypass H1-H3 and the node collector's privacy and buffering controls. Its HTTP
TLS overlay and internal load balancer are optional and disabled by default; their
configuration does not establish that the APIM route is deployed or working.

## Hop-by-hop behavior

| Hop | Persistence and possible loss |
| --- | --- |
| H0: application and SDK | The SDK implementation and settings are not present. Its local queue size, persistence, sampling, retry, shutdown and crash behavior are unknown. Telemetry may be lost before it reaches the node collector. |
| H1: application to node collector | The node collector accepts OTLP/HTTP on port 4318, with an 8 MiB request-body limit; it does not accept gRPC. The Service uses `internalTrafficPolicy: Local`: without a ready local endpoint there is no cross-node fallback. Rejection, a connection failure or an oversized request can lead to loss depending on SDK retry and buffering. An OTLP success response is **not proof** that the data has reached a persistent queue or a backend. |
| H2: node collector | All signals pass through the memory limiter, denylist, redaction and a batch processor before the exporter queue. Batches waiting in RAM are not protected by disk persistence. The node queue defaults to `/var/lib/otelcol-agent/queue` on a hostPath; queued data can be replayed after a collector restart on the **same node**, if the directory and files remain accessible. A drain does not itself necessarily erase the disk, but the queue does not follow workloads to another node. Losing or replacing that node or disk can lose its backlog. |
| H3: node collector to APIM | The exporter uses the configured APIM endpoint, gzip and a subscription key. Dev/UAT values use HTTPS, but the chart does not enforce the scheme. Transient failures are retried, subject to the queue and retry limits below. A full queue, failed disk write, permanent error or exhausted retry can lose data. A response from APIM does not establish durable gateway or backend ingestion; APIM's behavior is not defined here. |
| H4: APIM to gateway | This repository does not define APIM's forwarding, retries, queue or acknowledgement contract. Gateway HTTP TLS and the internal load balancer are independently optional and disabled by default. Confirm the route, TLS, authentication and network policy with the platform owners; do not assume APIM has a durable buffer. |
| H5: gateway | Traces pass through privacy processing and sampling; ADX traces wait in tail-sampling memory before batching and queueing. The default decision wait is 10 seconds, with room for 50,000 traces in the sampling processor. Pending sampling and batch data can be lost on a crash before enqueue. The gateway has separate ADX and Opik exporter queues on the same per-replica PVC by default. A PVC-backed queue can be replayed when the same replica returns with its original, accessible volume; disk failure, deletion or inability to reattach can still lose or strand data. |
| H6a: gateway to ADX | The ADX exporter sends traces, metrics and logs using `ingestion_type: queued`. Exporter acceptance is not evidence that a row is already queryable or retained. Confirm ingestion failures and retention in ADX; the retention commands in this repository are commented placeholders. |
| H6b: gateway to Opik | The Opik exporter sends traces only, with its own configured queue and retry limit. Opik's acknowledgement, storage and retention behavior are not defined here. A successful export is not proof of long-term retention. |

Sources: [node collector configuration](../../helm/gernas-otel-agent/files/agent-config.yaml),
[node Service](../../helm/gernas-otel-agent/templates/service.yaml),
[gateway collector configuration](../../helm/gernas-otel-gateway/files/collector-config.yaml),
[gateway Service](../../helm/gernas-otel-gateway/templates/service.yaml) and
[ADX tables and retention placeholders](../../adx/create-tables.kql).

### Sampling and privacy are also intentional data reduction

The gateway's baseline ADX trace sample and Opik trace sample both default to 100%.
Lowering them deliberately drops traces from the respective destination. The ADX
tail-sampling policies also select errors, high-risk, denied-policy and specified
human-approval outcomes. These policies are not an end-to-end guarantee: this chart
does not configure trace-ID-aware routing to its three gateway replicas. Spans from one
trace can therefore reach different samplers, making decisions on incomplete traces.
Late spans, sampling-buffer pressure and crashes can also affect completeness. See the
[upstream tail-sampling requirements](https://github.com/open-telemetry/opentelemetry-collector-contrib/tree/v0.161.0/processor/tailsamplingprocessor).

The agent applies its denylist and allowlist/redaction to traces, metrics and logs.
At the gateway, both trace pipelines apply both privacy processors, logs apply the
denylist only, and metrics apply neither. Attribute removal and value masking are
intentional; they are not proof that all sensitive content in every part of a payload
is sanitized. See the [attribute catalogue](../reference/span-and-llm-attribute-catalogue.md).

## Queue and retry limits

These are configured limits, not a guaranteed outage duration or recovery point
objective:

| Exporter | `queue_size` | Consumers | Maximum retry elapsed time | Per-attempt timeout |
| --- | ---: | ---: | ---: | ---: |
| Node collector -> APIM | 20,000 | 4 | 10 minutes | 30 seconds |
| Gateway -> ADX | 5,000 | 2 | 10 minutes | 30 seconds |
| Gateway -> Opik | 5,000 | 10 | 5 minutes | 30 seconds |

* In Collector 0.161.0, the default queue sizer counts **requests**, not individual
  spans, log records, metric points or bytes. The settings are not a single combined
  capacity across signals and replicas.
* Retry elapsed time bounds attempts to send an individual request; it is not the
  total time a request may spend waiting in the queue. Permanent errors may not be
  retried. When an enqueue fails because the queue is full or storage fails, that data
  does not enter the retry mechanism.
* The node and gateway `send_batch_size` values, 4,096 and 512 respectively, are
  **flush triggers**, not maximum batch sizes; no `send_batch_max_size` is configured.
  Their batch timeouts are 1 second and 2 seconds. Validate downstream request-size
  limits rather than calculating a fixed span capacity from these values.
* The gateway requests an 8 GiB PVC per replica by default. Node storage is limited by
  the available host filesystem: `queue.sizeLimit` is declared in values but is not
  used by the DaemonSet template, and no 8 GiB node quota is enforced by this chart.
* Neither collector config sets `fsync`; the 0.161.0 file-storage default is `false`.
  Recent writes may therefore be lost on a host or power failure even if an ordinary
  process restart can replay the queue. Disk capacity, I/O errors, file corruption and
  permissions remain failure modes.
* A timeout or lost acknowledgement can cause a sender to retry data already accepted
  downstream. Duplicates are possible; exactly-once delivery is not established.

See the versioned [exporter-helper queue and retry documentation](https://github.com/open-telemetry/opentelemetry-collector/tree/v0.161.0/exporter/exporterhelper),
[batch processor documentation](https://github.com/open-telemetry/opentelemetry-collector/tree/v0.161.0/processor/batchprocessor)
and [file-storage defaults](https://github.com/open-telemetry/opentelemetry-collector-contrib/blob/v0.161.0/extension/storage/filestorage/factory.go).

## Failure scenarios

| Event | Expected behavior and limitation |
| --- | --- |
| Node collector process/container restart | Already queued requests can be recovered from the same node disk; data still in memory can be lost. |
| Application moves to another node | New traffic uses the new node's local collector. The old node's pending queue does not migrate; it can only drain if the old node and collector remain available or later recover. |
| Node disk or node is lost | Its undelivered hostPath queue may be lost. A DaemonSet on another node has a different queue. |
| Gateway container restart, PVC enabled | Queued requests can be recovered using the same volume; in-memory sampling and batching data are not protected. |
| Gateway Pod rescheduled, PVC enabled | The same StatefulSet replica can resume from its PVC if the storage provider can reattach it. Confirm the actual storage class, topology and retention policy; the class name alone is not proof of its reclaim behavior. |
| Gateway persistence disabled | The chart uses `emptyDir`. It can survive a container restart within the same Pod, but its queue is lost when that Pod is removed or rescheduled. |
| Downstream outage | Queues can absorb a bounded amount while requests are retried. Queue capacity, disk space, retry expiry and permanent errors can cause loss before recovery. |

## Rollout and monitoring checks

1. **Check the current chart selectors.** Both workload selectors require
   `app.kubernetes.io/component`, but the default pod labels do not include it.
   Kubernetes requires the selector to match the pod template, so the default
   workloads will be rejected unless the labels are supplied or the templates are
   corrected. In each chart's values, set `podLabels` to include
   `app.kubernetes.io/component: agent` for the agent or
   `app.kubernetes.io/component: gateway` for the gateway, and validate rendered
   manifests. See the
   [agent helpers](../../helm/gernas-otel-agent/templates/_helpers.tpl) and
   [gateway helpers](../../helm/gernas-otel-gateway/templates/_helpers.tpl).
2. **Provision writable storage directories.** Neither collector config sets
   `create_directory`; version 0.161.0 defaults it to `false`. The configured `queue`
   subdirectory must already exist and be writable by UID/GID 10001. Both configs also
   enable compaction without specifying its directory; the upstream Linux default is
   `/var/lib/otelcol/file_storage`. Verify that the effective compaction directory
   exists and is writable too. The node chart mounts only its configured hostPath and
   both containers use a read-only root filesystem. Validate these conditions in the
   actual image and cluster before relying on recovery.
3. Keep the gateway's fixed collector queue path aligned with its
   `persistence.mountPath`; changing only the mount path can put the queue outside the
   intended volume. Verify PVC provisioning, reattachment and retention, node disk
   capacity and permissions, and the APIM-to-gateway ingress path.
4. Monitor queue size and capacity, `otelcol_exporter_enqueue_failed_*`,
   `otelcol_exporter_send_failed_*`, receiver refusals, collector restarts, disk space
   and ADX ingestion failures. Collector metrics are exposed on port 8888; PodMonitor
   is disabled in both base values files, although the agent Dev/UAT overlays enable it.
5. Test the actual failure cases: stop and restart a collector with a known backlog,
   interrupt each downstream hop, verify queue growth and replay, and compare emitted
   IDs against each destination. Test node replacement separately from process restart.

## Related document

[Why these buffers use persistent queues](persistent-queue-rationale.md)

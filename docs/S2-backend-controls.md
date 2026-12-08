# S2 Backend controls and retention

## SCRUM-52 · Import and API review

| Control | Evidence | Remaining action |
|---|---|---|
| Upload size and format | Flask's `MAX_UPLOAD_MB` defaults to 50 MB. Tests cover HTTP 413 and invalid uploads. The validator accepts CSV, JSON Lines and TXT and rejects non-UTF-8 and binary input. | Consider a per-client quota and request throttling in SCRUM-33. |
| File placement | The application uses its own upload ID for staging and watch paths, sanitizes the original filename for metadata, then atomically moves the validated file. Tests cover path isolation and stage cleanup. | Keep the watch directory writable only by the intended service account and avoid shared writable host paths. |
| Search input and export | Search constructs queries from validated filters and bounds pagination. Exports are bounded. | Require authentication and appropriate roles for search, export and upload in SCRUM-32. |
| Network exposure | By default, Compose publishes the web app and Kibana on loopback. Elasticsearch, MongoDB, Redis and Kafka stay on the backend network. | Keep this deployment local. Put real access control and TLS in place before exposing it; review Kibana separately because Flask access controls do not cover it. |

The current app accepts requests without user authentication. Loopback
binding limits reachability, with no per-user authorization boundary on that
host. This is a configuration and code review backed by the existing unit and
integration checks. SCRUM-32 and SCRUM-33 own the outstanding controls.

## SCRUM-53 · Quality, retention, replay and traceability

| Store | Current behavior | Operating policy |
|---|---|---|
| Uploaded files and Logstash state | Uploaded source files remain in the watch folders with their IDs. Logstash tracks read files in sincedb and keeps Elasticsearch mapping failures in its dead letter queue. | Treat files, DLQ and indexes as separate copies. Review disk use and rejected records before any approved cleanup. |
| Kafka (optional, PR #24) | `security-events.v1` is configured for 24 hours or 256 MiB per partition, subject to segment cleanup. The local broker has one replica. | Verify that offsets still exist before planning a replay. Keep Kafka internal and use synthetic events for recovery drills. |
| Elasticsearch | Daily `security-logs-*` indexes use a strict mapping. No automatic index deletion policy is configured. | Review age and volume. Configure and approve a deletion policy before using real data. |
| MongoDB | Upload metadata and search history persist without TTL. The optional detection worker (PR #25) sets a 48-hour TTL after a window ends for counting state. Incidents have independent retention. | Track metadata and evidence together when reviewing retention. Keep durable incident history separate from temporary rule state. |

Trace an upload using its receipt ID, SHA-256, row totals, and Elasticsearch
`file.id`. The reconciler distinguishes searchable documents from rows tagged
as parse failures. Review API and Elasticsearch counts together when a total
looks wrong.

In a scratch Kafka stack, use PR #24's documented recovery check. It compares
1,000 Kafka event IDs with Elasticsearch document IDs and verifies replay
updates the same documents. A new submission through the ingestion API gets
a new upload ID, so use retained Kafka offsets when testing replay of the same
events. For the default direct pipeline, validate a reimport by its new
`file.id`, and treat duplicate source content as a new upload.

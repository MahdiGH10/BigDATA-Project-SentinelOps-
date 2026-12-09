# SentinelOps system design and acceptance evidence

## System context

The operator uploads security logs or runs the simulator. The analyst searches events and reviews dashboards. The auditor needs an attributable history of incidents and a monthly report. Contributor-owned log content is untrusted input.

```mermaid
flowchart LR
    Operator["Operator"] -->|"Uploads logs and runs the demo"| SOC["SentinelOps"]
    Producer["Synthetic log source"] -->|"Continuous events"| SOC
    Analyst["SOC analyst"] -->|"Searches and investigates"| SOC
    Auditor["Auditor"] -->|"Reviews monthly totals and incident history"| SOC
```

## Containers and deployment

```mermaid
flowchart LR
    Analyst --> Flask["Flask UI and API"]
    Analyst --> Kibana
    Simulator --> Logstash
    Flask -->|"Atomic move into shared volume"| Logstash
    Logstash -->|"Default profile"| ES[Elasticsearch]
    Logstash -->|"Opt-in streaming profile"| Kafka
    Kafka --> Indexer[Logstash indexer] --> ES
    Kibana --> ES
    Flask --> ES
    Flask --> Mongo[MongoDB]
    Flask -->|"Stats cache"| Redis
    Reconciler -->|"Counts by file.id"| ES
    Reconciler -->|"Upload metadata"| Mongo
    Kafka -.-> Worker["Detection worker in review"]
    Worker -.->|"Incident and simulated block"| Mongo
```

Compose publishes Flask and Kibana on loopback in development. Elasticsearch, MongoDB, Redis, and Kafka stay on the internal network. The optional Kafka broker uses one replica and its topic has both time and byte retention limits. A broker or volume loss can destroy the retained backlog. Recovery tests cover an indexer outage. Elasticsearch daily indexes have no automatic lifecycle policy in this configuration.

```mermaid
flowchart TB
    Browser["Host browser"]
    subgraph Host["Single Docker host"]
      subgraph Network["Compose backend network"]
        Web["Flask and reconciler"]
        K["Kibana"]
        LS["Logstash"]
        Storage["Elasticsearch, MongoDB, Redis"]
        Optional["Optional Kafka + Logstash indexer"]
      end
      Volumes["Named data volumes + shared upload watch directory"]
    end
    Browser -->|"127.0.0.1:8000"| Web
    Browser -->|"127.0.0.1:5601"| K
    Web --> Storage
    K --> Storage
    LS --> Storage
    LS --> Optional --> Storage
    Web --- Volumes
    LS --- Volumes
    Storage --- Volumes
    Optional --- Volumes
```

| Data owner | What it stores |
| --- | --- |
| Elasticsearch | Normalized events in the strict security log template. The Kafka indexer uses the normalized event ID as the Elasticsearch document ID. |
| MongoDB | Upload format, size, checksum, status and reconciliation counts in `uploads`, plus search activity in `search_history`. Incident state enters through the worker and inbox PRs. |
| Redis | The application caches complete stats responses under `cache:stats:v4:days=N` for 30 seconds. A Redis read failure falls back to Elasticsearch. Sessions, rate limiting and live updates remain separate work. |
| Kafka | Short-lived normalized event backlog. Retained records can be replayed by a consumer group. |

## Upload sequence

1. Flask validates the CSV and returns a receipt after staging and atomically moving the file.
2. Logstash discovers the file, normalizes its rows and indexes the events.
3. Elasticsearch makes the events searchable on refresh.
4. The reconciler counts documents by upload ID and records progress in MongoDB. The UI reads this status.

## Kafka recovery sequence

1. Logstash normalizes events and publishes them to Kafka.
2. During the indexer outage, the broker retains accepted events within its configured limits.
3. The indexer resumes consumption and writes each event with a stable document ID.
4. Replaying retained records writes the same IDs. Test the count and the IDs after replay.

## Incident resolution sequence under review

1. After access control is implemented, Flask identifies the analyst from their session and authorizes the action.
2. The API conditionally updates an allowed incident state and records the actor and timestamp with the state change.
3. The inbox shows the saved action. Resolution timestamps supply the evidence for the MTTR calculation.

## Acceptance evidence

Run `python3 scripts/check_soc_upload.py --base-url http://localhost:8000` on a disposable or development instance. It creates a synthetic upload and leaves the evidence in the target stack. A run checks totals for each family and normalized fields on returned samples. It does not exercise browser rendering.

| Development run on 2026-12-09 | Result |
| --- | --- |
| Five families in one CSV | 5,000 accepted, 5,000 searchable, 0 rejected |
| Request to receipt | 0.051 s |
| Receipt to all rows searchable | 17.726 s |
| Receipt to MongoDB status indexed | 20.259 s |
| Direct TCP stream batch | 10,000 distinct events indexed, 0 duplicate documents, p50 2.535 s, p95 4.174 s |
| Redis stats cache | PING succeeded. First request missed, second hit, and the live key had a 30 s TTL. |

Both runs used the already-running development stack. The stream was sent as a burst through the direct Logstash TCP input and timed from batch submission to Elasticsearch observation. It excludes Kafka and the browser. Its bind mounts may differ from a clean checkout of develop, and the sampled timings are one run. Record the exact image versions and revisions before repeating for release evidence. Measure stream source to Elasticsearch and stream source to browser separately. Report p50 and p95 across unique events, duplicate counts after replay, and recovery time after an indexer restart. The 500 ms browser target remains unverified.

The [Kafka recovery workflow](https://github.com/MahdiGH10/BigDATA-Project-SentinelOps-/actions/runs/47199982192) covers indexer downtime and replay. The [worker integration PR](https://github.com/MahdiGH10/BigDATA-Project-SentinelOps-/pull/31) covers detection and replay. The follow-up Scenario C change persists simulated blocks and opens disallowed-country incidents. The [Kibana integration PR](https://github.com/MahdiGH10/BigDATA-Project-SentinelOps-/pull/32) carries the read-only dashboard and saved objects. The monthly compliance operator command is in review. SOC notification delivery, a browser report export, and authenticated incident actions remain open.

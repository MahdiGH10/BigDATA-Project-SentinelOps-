# SCRUM-57 — Kafka streaming and recovery

Approved as the first Kafka and ML milestone. Implement on a branch from develop.

- Add an opt-in Compose overlay with one internal Kafka broker, a persisted topic and a separate Logstash indexer. Use the bundled Kafka integration. Keep the existing Compose mode available.
- In Kafka mode all four inputs keep the shared normalizer. Publish normalized JSON to `security-events.v1` and preserve its `event.id` through replay. Elasticsearch writes use that ID and the existing daily index names.
- Keep the watch folders and the reconciler's per-file Elasticsearch counts. Keep Kafka and the indexer internal.
- Scope includes the Compose overlay, Kafka Logstash configs, README and a repeatable recovery check. The model and incident UI have separate milestones.

## Acceptance

- Stop the indexer, publish 1,000 uniquely identified synthetic log messages, start the indexer and compare Kafka event IDs with Elasticsearch document IDs.
- Replay the Kafka batch and verify that it creates no extra documents. Record timing and validate the normal mode configuration.
- Confirm an upload still goes through Logstash and its indexed count remains correct.
- Document the local single-broker limits and start commands.

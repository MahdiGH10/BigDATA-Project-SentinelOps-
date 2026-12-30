# SCRUM-66 · Logstash monitoring and ingestion

Verify the monitoring API independently of indexed events. Keep the existing
TCP fallback and honest degraded/down states. In Kafka mode require the
kafka-raw pipeline in addition to the four file and stream pipelines.

Scope: this brief, compose/kafka.yml and webapp/tests/test_health.py.

## Reproduction

Use an isolated Compose project with fresh volumes and the watch directories
created by setup-dev.sh. Start Logstash and Elasticsearch, then repeat with
compose/kafka.yml, including the indexer. For each run, atomically move a
one-row CSV to data/watch/csv with a fresh 32-character hexadecimal ID.
Compare the count in Elasticsearch for that file.id with the responses to
GET / and GET /_node/pipelines inside the Logstash container on port 9600.
Repeat after restarting only the isolated normalizer.

## Observations on d1c55aa

- Logstash 8.15.3, direct indexing, 384 MiB heap. The API was green with
  no pipelines during startup. All four appeared and the row was indexed
  by the 84-second sample.
- Kafka overlay, 512 MiB normalizer heap. The normalizer returned empty
  replies (curl 52) through the 95-second sample while the row was indexed
  by the 18-second sample. The indexer API returned HTTP 200.
- After restarting the isolated normalizer, a new row was indexed by the
  11-second sample. The API recovered by the 61-second sample and listed
  all five pipelines. These times are relative to the first probe.
- A restart can restore monitoring, but the underlying cause is unknown.
  A TCP connection alone does not establish ingestion or pipeline readiness.

## Done when

- [ ] The default stack expects four pipelines and the Kafka stack expects five.
- [ ] Tests cover missing pipelines, empty responses, closed ports and recovery.
- [ ] The isolated observations and limitations are recorded in Jira.
- [ ] Web tests and Compose validation pass.

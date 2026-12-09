# SCRUM-62 · Shadow authentication scoring

The opt-in scorer reads closed five-minute authentication windows from
Elasticsearch after Kafka indexing. The existing rule worker remains responsible
for incidents. Model output is written to MongoDB in `ml_shadow_scores` only.
There is one document per model version, IP and window. Repeated scoring updates
that document. Scores expire after seven days. Each scan revisits the last three
closed windows to pick up late indexing within that horizon. Older arrivals
stay searchable in Elasticsearch but are outside this shadow experiment.

The image trains and calibrates the same Isolation Forest as the offline
benchmark using fixed synthetic seeds. A lower score indicates greater
anomaly. The benchmark missed all 20 injected incidents. Shadow scores are
experimental measurements.

Run with these overlays and explicitly select the profile:

```sh
docker compose -f docker-compose.yml -f compose/kafka.yml \
  -f compose/detection.yml -f compose/ml-shadow.yml --profile ml-shadow \
  up -d --build
```

Scope covers the offline training script and pinned requirements, scorer and
Compose overlay, and an isolated integration test. The integration path
includes file upload and live TCP, Kafka, Elasticsearch, rule incidents,
shadow scores, Redis stats and the embedded Kibana dashboard.

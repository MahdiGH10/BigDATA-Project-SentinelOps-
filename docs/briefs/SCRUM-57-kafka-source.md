# SCRUM-57 · Kafka-first live input

```text
Live producer → security-raw.v1 → Logstash normalization
                                       ↓
File upload → watched folder → Logstash normalization
                                       ↓
                              security-events.v1
                              ↙                ↘
                      Logstash indexer       Rule worker
                              ↓                ↓
                      Elasticsearch          MongoDB
                              ↓
                           Kibana
```

The Kafka Compose overlay creates both topics. The simulator can publish to
the raw topic at two events per second. Logstash normalizes those records and
derives a stable event ID from the topic, partition and offset. Replaying a
retained raw record updates the same indexed document. Keep a topic's identity
when replaying. Recreating a topic can reuse offsets and is a separate recovery
operation. The existing TCP simulator transport also works in the basic stack.

From a checkout configured with the repo's usual environment file:

```sh
make kafka-live-up
make kafka-live
# In another terminal, stop only the simulator.
make kafka-live-stop
```

Use `make kafka-live ARGS="--count 20"` for a shorter test. Open the
authentication dashboard and select 15 minutes. The integration test exercises
buffering during a normalizer outage, raw replay and a live event reaching
Elasticsearch. It verifies the recent Kibana embed and reports search visibility
timing, which is distinct from browser rendering latency.

# Engineering journal

One entry per story: what was built, why, what I must be able to explain.

## 2026-11-24 · S1 foundation (SCRUM-15/16/17/18/19/20)
- Compose stack: ES, Kibana, Logstash, MongoDB, Redis, webapp; only 8000/5601 published on localhost.
- One strict schema (`security-logs-*`); four pipelines share `90-normalize.conf` so every format lands identical.
- GeoIP only on public IPs; private/test IPs stay without country (no invented evidence).
- Explain: why `dynamic: strict`, why an atomic move into the watch folder, why `es-init` owns the template.

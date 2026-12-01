# Engineering journal

One entry per story: what was built, why, what I must be able to explain.

## 2026-11-24 · S1 foundation (SCRUM-15/16/17/18/19/20)
- Compose stack: ES, Kibana, Logstash, MongoDB, Redis, webapp; only 8000/5601 published on localhost.
- One strict schema (`security-logs-*`); four pipelines share `90-normalize.conf` so every format lands identical.
- GeoIP only on public IPs; private/test IPs stay without country (no invented evidence).
- Explain: why `dynamic: strict`, why an atomic move into the watch folder, why `es-init` owns the template.

## 2026-12-01 · SCRUM-19 ingestion fix (silent data loss)
- Symptom: all services healthy, `/health` green, but 6 sample files (~12k lines) gave only 2 ES docs.
- Cause: Logstash 8 adds `[event][original]`; the `dynamic: strict` template rejected 6,034 events with
  `strict_dynamic_mapping_exception`. Logstash logged WARNs only, so nothing looked broken ("faux vert", AMDEC risk R03).
- Fix: drop `[event][original]` in `90-normalize.conf` before the `prune` safety net.
- Proof: re-ingested the 3 samples (new file ids; read files are tracked in sincedb): 6,037 docs, 0 rejections;
  per `file.id`: csv 2011 (header excluded), jsonl 2012, txt 2012; malformed lines kept and tagged.
- Explain: why strict mapping makes upstream additions fatal, and why upload status must come from ES counts per
  `file.id` (SCRUM-23) rather than from "file moved".

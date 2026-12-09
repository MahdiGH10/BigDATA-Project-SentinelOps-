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

## S2 backend verification (SCRUM-21/23/24/25/26)
- SCRUM-21 validates file shape and stages uploads before handing them to Logstash.
- SCRUM-23 takes Elasticsearch counts per file ID and publishes them as upload status.
- SCRUM-24 exposes bounded search, filters and CSV export. SCRUM-25 reports SOC totals and dependency health.
- SCRUM-26 measures three formats from API acceptance to search visibility, with the stack warmed up first.
- The [S2 controls review](S2-backend-controls.md) records the local deployment boundary and the retention and replay policy.

## 2026-12-02 · SCRUM-31 Kibana security dashboard

- The Figma layout puts the failure timeline and IP ranking side by side, with the GeoIP map below. SentinelOps displays the saved dashboard panels and provides its own period and refresh controls.
- The three panels read the same Elasticsearch log data. The timeline shows spikes, the ranking identifies recurring source IPs, and the map shows the approximate locations that Logstash GeoIP resolved.
- Verification with the demo data found 3,708 failed logins in the timeline, of which 2,556 had GeoIP coordinates. The ten IP counts matched Elasticsearch.
- Explain how the time picker changes the same period across all panels and how a single NDJSON file restores the dashboard, its panels and the data view.
- The dashboard selector now also covers intrusion attempts, sensitive-resource access, firewall and IDS, and compliance audit. The embedded views always open in Kibana viewing mode.

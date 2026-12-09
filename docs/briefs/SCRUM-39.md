# SCRUM-39 · Scenario C worker rules

This slice extends the Kafka authentication worker. It records a simulated
block in MongoDB when five distinct failures open an incident. The simulation
has no network side effects. It also opens one high-severity incident per
successful login event with a GeoIP country outside the configured allowlist.
Require a public source IP and a normalized country. An empty allowlist
disables the country rule. Replay preserves the original incident and block.

Scope: detection worker, detection Compose configuration, shared Logstash
normalization, worker unit tests and scratch integration checks. SOC notification delivery and the SQL
injection rule remain separate slices.

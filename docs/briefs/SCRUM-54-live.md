# SCRUM-54 · Combined Kafka and operations acceptance

Use a dedicated test project named sentinelops-test, with the raw Kafka input
from PR #41, operations from #43, and the ML profile. Use a local administrator,
a local mail sink and a local webhook receiver. The test creates synthetic
data, restarts the scorer, sends a test notification and closes its own incident.

From the test project root, supply CHECK_USERNAME and CHECK_PASSWORD via the
environment and run CHECK_RAW_KAFKA=1 python3 scripts/check_shadow_pipeline.py.
The stack must use .env.test, web port 18000, Kibana port 15601 and Mailpit 8025.
The check imports the saved objects if the test instance has no dashboards.

The fixture uses a completed window so scoring can run immediately. It checks
one successful CSV login and five raw Kafka failures from the same IP. Verify
the six searchable records, one incident and block, five evidence links, one
score after restart, both deliveries, Redis, the audited PDF and resolution.
The default CI path continues to exercise CSV and TCP ingestion.

# SCRUM-63 · Release candidate dependency review

The combined candidate a1b1698 failed dependency review in PR #48. The web app,
worker and shadow scorer share PyMongo 4.8.0. The first version covering all three
findings is 4.18.3 (GHSA-vp6j-j7w5-5xjj, GHSA-v4x9-3549-crwv and
GHSA-98qm-wvgf-w4cf).

Scope: this brief and the PyMongo pins in webapp/requirements.txt,
worker/requirements.txt and ml/requirements.txt. Keep the dependency review
policy and the MongoDB 7 service unchanged.

The Kafka source check also needs to sign in before requesting the protected
Kibana page. Use the existing session helper in scripts/check_kafka_source.py
and a temporary auditor in .github/workflows/kafka-source.yml. Keep the
dashboard access rules and replay assertions intact.

## Done when

- [ ] All three services install the same patched driver.
- [ ] Web and worker tests, Compose validation and the shadow image tests pass.
- [ ] The integrated PR passes dependency review and its live pipeline checks.
- [ ] The source check verifies the authenticated 15-minute embed.
- [ ] Record the tested commit and results in SCRUM-63 and SCRUM-54.

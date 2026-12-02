# SCRUM-31 — Kibana security dashboard

- **Status** — Approved for implementation
- **Implementation branch** — `feat/SCRUM-31-kibana` from `develop`

This covers the Kibana requirements in Module 2 and the web integration on pages 22–23 of the course PDF. From SentinelOps, open **Kibana** to see when logins failed, which IPs failed most often, and where failures with GeoIP data came from. Kibana reads the logs that Logstash has already put into Elasticsearch.

[SCRUM-31 acceptance criteria](https://mgharbi031.atlassian.net/browse/SCRUM-31) · [Figma Kibana screen](https://www.figma.com/design/aNiKScIbkOlA4xfSz2Fini/SentinelOps-%E2%80%94-SOC-Product-UI-v1?node-id=2-826)

## Visualizations

Use the `security-logs-*` data view with `@timestamp` as its time field. The authentication timeline compares successes and failures. The ranking and map count authentication failures.

| Panel | What it shows |
| --- | --- |
| **Authentifications réussies et échouées** | A Lens column chart comparing successful and failed authentication events in time buckets based on `@timestamp`. |
| **Carte des échecs de connexion géolocalisés** | A Kibana map based on `source.geo.location`. Plot or group only events with coordinates supplied by GeoIP. Failed logins are a signal to investigate. GeoIP gives an approximate source location. Events without coordinates still count in the timeline. |
| **Top 10 des IP par échecs de connexion** | A horizontal bar chart counting failures by `source.ip`, highest first, up to ten IPs. Events without a source IP are excluded from this ranking. |

Save the two charts in Lens and the map in Kibana Maps. Place the timeline and IP ranking side by side above the full-width map on **Sécurité et authentification**. Use a shared time picker with a default of the last 30 days and enable refresh every minute. Users can change the period and pause refresh.

Add one dashboard per remaining Scenario C log family. Intrusion panels cover detections by time and type, plus failed-login IPs to investigate. Sensitive-access panels cover file and database activity, resource paths and accounts that accessed the confidential demo paths. Firewall and IDS panels cover activity, decisions and targeted destination ports. Audit panels cover administrative activity, change types and accounts.

## Export and restore

Export the five dashboards and their related saved objects from Kibana 8.15.3 into `kibana/exports/security-dashboards.ndjson`. The file includes fifteen panels and the shared data view. Keep the dashboard IDs stable for the app links. The export contains dashboard definitions and references.

In the README, explain how to import the bundle into the default Kibana space from **Stack Management → Saved Objects → Import**, open the dashboard, and re-import with overwrite to update the same objects. Include the import step in the demo setup.

[Elastic saved object export and import](https://www.elastic.co/docs/extend/kibana/key-concepts/saved-objects/export)

## Kibana page in SentinelOps

Add `GET /kibana` to the existing pages blueprint and **Kibana / ELK** to the main navigation. Use the shared French layout with Figma’s dark palette and accent colors. Embed the selected dashboard in a responsive, titled iframe that opens in viewing mode. Keep the dashboard selector in SentinelOps. Put period selection and refresh in the SentinelOps toolbar.

Build the embed URL for the browser-facing hostname using the published `KIBANA_PORT` from Compose. Dev defaults to 5601 and staging uses 5701. Show a clear status while loading and when the dashboard is missing or unreachable.

[Elastic dashboard embedding guide](https://www.elastic.co/blog/how-to-embed-kibana-dashboards)

## Files in scope for implementation

| Files | Change |
| --- | --- |
| `kibana/exports/security-dashboards.ndjson` | Saved dashboards, visualizations and data view. |
| `docker-compose.yml`, `webapp/app/config.py` | Give the web app the published Kibana port and launch Kibana with the design’s dark theme. |
| `webapp/app/routes/pages.py`, `webapp/app/templates/kibana.html` | Add the page and main navigation entry. |
| `webapp/app/templates/base.html`, `webapp/app/static/css/app.css`, `webapp/app/static/js/common.js` | Extend the shared shell for the Kibana theme and remove the superseded external sidebar link. |
| `webapp/app/static/js/kibana.js`, `compose/dev.yml` | Handle dashboard loading in the browser and keep local setup notifications out of the demo. |
| `webapp/tests/test_pages.py` | Cover navigation, page rendering, and the default and staging dashboard URLs. |
| `webapp/tests/test_openapi.py` | Scope API coverage to endpoints outside the HTML pages blueprint. |
| `README.md`, `docs/JOURNAL.md` | Record the import and demo steps and what to explain at the defence. |
| `docs/screenshots/kibana.jpg`, `docs/screenshots/kibana-mobile.jpg` | Show the live dashboard embedded in the app on desktop and mobile. |

## Done when

- [ ] Each of the five Kibana 8.15.3 dashboards displays three panels with indexed data. The selected time period applies to each panel and the dashboard refreshes every minute.
- [ ] For a fixed time range, compare the authentication failure count and top IP counts with Elasticsearch. Verify mapped events have GeoIP coordinates and that failed events from other categories are excluded.
- [ ] Import the single NDJSON bundle into a clean Kibana 8.15.3 instance and open the five dashboards with their panels. Re-import with overwrite and verify the dashboard IDs and saved-object counts stay the same. Commit the verified bundle on the feature branch.
- [ ] Open the Kibana page from the main menu in the browser. Verify the embedded panels, the SentinelOps period and refresh controls, and the loading and failure states. Check the layout at desktop and narrow widths. Confirm the staging port through the app configuration and tests.
- [ ] The handoff’s container test and Ruff command and `make config-all` pass. The implementation PR includes the checks and screenshots of the dashboard and app page.

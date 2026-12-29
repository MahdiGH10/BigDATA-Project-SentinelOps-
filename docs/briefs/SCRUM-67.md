# SCRUM-67 · Notification recovery

A sender can stop after the recipient accepts a message but before MongoDB
records success. The crash probe produced two deliveries and only one recorded
attempt for each channel. Keep retries and make the uncertainty auditable.

Scope: this brief, worker/notify.py, worker/webhook_sink.py and the notification
tests under worker/tests. Update the two sender doubles in webapp/tests/test_alert_health.py
and webapp/tests/test_alert_routes.py to verify the delivery identity. No new
services or changes to the web API.

## Done when

- [ ] The claim records the attempt before sending; recovery preserves the
  unconfirmed outcome and does not exceed the existing attempt limit.
- [ ] A late sender cannot overwrite a newer claim.
- [ ] A retry reuses the delivery identity, including for test notifications.
- [ ] The demo webhook receiver accepts a repeated key only once within its
  bounded in-memory history. External receivers must implement deduplication
  themselves. SMTP Message-ID helps correlation but cannot guarantee delivery
  exactly once.
- [ ] Exercise the interrupted send and verify the audit and retry behavior
  against MongoDB, then run the web tests and Compose validation.

# SCRUM-41 · Incident inbox, first slice

Read the incident records from the Kafka worker (SCRUM-58). Show a recent
incident queue and an investigation page with the reason, state, source IP,
window and associated Elasticsearch evidence. Follow Figma frames 02 (2:20)
and 03 (2:129) for layout and interactions. Keep the existing Flask shell.

Acceptance: list and open a worker incident, expose links to the real event
IDs, handle missing evidence, MongoDB failure and an empty queue. This slice
is read-only. Assignment, analyst notes, resolution and MTTR remain follow-ups
under SCRUM-41.

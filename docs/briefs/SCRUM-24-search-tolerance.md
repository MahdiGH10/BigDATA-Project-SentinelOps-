# SCRUM-24 · Tolerant log search

Plain searches of up to eight words use exact matching first, then bounded
fuzzy matches on log messages and prefix matches on the last word. Short
words, identifiers and explicit search syntax retain standard matching.
Searches without a text query retain newest-first ordering. An explicit sort
or structured filter still applies. CSV export uses the same search query.

Scope covers the search builder, explorer controls, OpenAPI and verification
with a CSV uploaded through the normal API. No index mapping change is needed.

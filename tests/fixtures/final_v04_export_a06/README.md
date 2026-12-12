# Saved a06 approved-export regression input

These are reduced, unmodified records copied from the user's real host run `results/final_v04_e2e/20261212-060839/` (schema `eduagent_inc_20261212_a06`). `postgres_snapshot.json` is the actual PostgreSQL snapshot produced before export failed; the analysis JSON is the current edited DOCX result at the production output path `analysis/<material-id>.json`.

The pair contains only synthetic acceptance content and no DSN or credential. It preserves current and historical moderation rows, material versions, stage input/output digests, the approved DOCX row, and the rejected TXT row so tests can reproduce approval filtering and stage lineage offline. It is an immutable regression fixture, not a new inference or a current live database query.

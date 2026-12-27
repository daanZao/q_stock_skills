# Fixtures provenance (#409)

`manifest_candidate_456_preview_pre_amendment.json`

- Source: GitHub branch `research/455-alpha191-ir-distribution`, commit `14f52d93dc55a8902018b4b47f5f05d84ad8cc72`, path `files/research-455/results/artifact_snapshots/local_screened_absir1p2_xi0p5_manifest_candidate.json` (published by #456 Resolution §4).
- Byte SHA256: `6f91c02a310d177039c8a15593aa34f141212c1ca7c1c04ec43b75b7510b4a66` (identical to the committed file bytes).
- Embedded `manifest_hash` (content-addressed recipe hash excluding `approval`): `sha256:5f3eb89da6e52344c7c55e96f764b4dc30a54799456068a643d449f827d6449f`.
- Why unmodified copy is kept: it is a pre-#408-amendment preview (generated against #405 A.1 without `warmup_max_missing_slots`). The test suite proves (a) it fails the final v1 Schema solely for missing `warmup_max_missing_slots` (plus the derived `research_config_hash` recomputation note), (b) its legacy `manifest_hash` matches the legacy payload rule, and (c) adding `warmup_max_missing_slots=20` and recomputing hashes via `migrate_manifest_add_warmup` passes all final Schema + cross-field invariants.
- This fixture is a historical research test input only; it must NOT be copied into a production Factor Store as-is.

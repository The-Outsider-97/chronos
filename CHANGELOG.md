# Changelog

## 3.1.0 — Strategic setup and temporal plans

- Added five distinct predefined opening formations and a portable Custom editor
  with save/load/update/rename and explicit private deployment commitments.
- Extended the existing movement limit to new-match choices 3/4/5/6 (default 5),
  preserving historical 1–9-slot v2 saves through explicit migration.
- Added optional one-slot tactical delays, disabled by default, with authoritative
  validation, deterministic resolution, timeline editing, logs and replay.
- Extended SLAI formation choice, temporal candidate generation, opponent modelling,
  conditioned learning schema, bounded search budgets and configurable heuristic
  second-turn continuation. Added explicit SLAI–SLAI self-play configuration.
- Bound action, learning, opponent and experiment identities to the new contracts.
- Hid live deterministic AI seeds and restricted full export to completed games;
  unfinished games continue to save privately. Fixed CRLF ledger rotation.
- Added functional/property/regression tests, browser verification workflow,
  reproducible factorial and controlled search benchmarks. See
  [implementation and evidence](docs/STRATEGIC_EXPANSION.md) for verified results
  and unresolved verification and balance limits.
- Fixed a crash after any turn in which a player used a tactical delay against SLAI (the opponent reader rejected the `delay` entry as a piece; regression test added).
- Integration fixes after merging: opponent models stay keyed per kind of opponent *and*
  rule configuration, while the panel and the explanation show the readable kind
  plus a short rule-set tag; the stored-model test expects the new key form; a
  reordered opponent sample is kept only while it is still a legal plan; the
  rules error for bad delay settings now names the delay settings; `.e2e-artifacts/`
  is ignored by git.

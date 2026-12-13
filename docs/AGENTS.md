# DSMR documentation instructions

Scope: documentation beneath this directory. Read the root
[AI policy](../AI_POLICY.md), [engineering guidance](../AGENTS.md) and the
implementation relevant to the document.

- Keep user-facing behavior in `sensors.md`, development workflow in
  `development.md`, installation/overview in the root README and runtime
  architecture in `home-assistant.md`. Link to canonical explanations rather
  than duplicating long sections.
- Verify entity keys, names, units, precision, availability, protocol
  applicability and configuration steps against the actual code and tests.
  Distinguish live measurements, estimates, confirmed static metadata and
  informational limits. Do not claim electrical protection or automatic
  load switching that the integration does not provide.
- Document unsupported capabilities explicitly and distinguish unverified
  hardware from a confirmed parser limitation. Cite primary specifications,
  exact sections/tables and released parser mappings for register semantics;
  state any unresolved specification discrepancies.
- Describe numerical zero, `unknown`, `unavailable` and unsupported
  channels as different states. A zero voltage does not establish a missing
  installed phase; document the Fluvius 5B reference-phase/forced-zero
  limitation and distinguish reported values from physical measurements.
  Explain dashboard selection separately; do not promise automatic
  suppression of valid readings. Link to the canonical
  [directional phase power reference](sensors.md#directional-phase-power).
- For capability-dependent precision, distinguish the native value/type,
  integration suggestion, Core's unit-adjusted stored suggestion and explicit
  user display preference. Document temporary unknown capability after reload,
  when re-identification updates the default, and limits of persistence.
  Do not equate an entity property test with browser or registry validation.
- Verify current version claims against released metadata and actual CI
  versions. Separate tested versions from minimum supported versions,
  merged main from draft PR behavior, and synthetic tests from hardware.
- Apply the root [mandatory knowledge-capture rule](../AGENTS.md#mandatory-knowledge-capture-and-documentation-maintenance).
  Review documentation after every completed engineering/review task; update
  the relevant canonical user/developer material when verified behavior,
  procedures, limitations or guidance change. Record the disposition even
  when no update is necessary. Preserve task authorization boundaries.
- Update related README/architecture/reference sections when behavior changes.
  Check relative links, headings, examples and code fences against current
  repository paths. Keep examples synthetic and free of private meter or
  account information.
- Report validation limits and unresolved deprecations under the root rules;
  never claim a documentation-only change establishes runtime compatibility.

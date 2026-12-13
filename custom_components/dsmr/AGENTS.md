# DSMR integration instructions

Scope: this directory and its descendants. Read the root
[AI_POLICY.md](../../AI_POLICY.md), [AGENTS.md](../../AGENTS.md) and the
[Home Assistant integration guide](../../home-assistant.md) first.
For source strings and translations, also read
[translations/AGENTS.md](translations/AGENTS.md).

## Runtime and configuration

- Keep runtime state, transports, tasks, callbacks and subscriptions owned by
  the correct config entry. Initialize runtime data before forwarding platforms.
  Cancel and await the reader on unload; preserve cancellation, reconnect and
  cleanup of listeners. Do not mix data across entries.
- Use supported Home Assistant async APIs and avoid blocking I/O in the event
  loop. Make setup, reload, clear and unload safe for existing entries.
- Validate options before saving, preserve unrelated options and require
  explicit confirmation for physical connection data. Use a coherent
  configuration generation across consumers until reload.
- Mijn Liander suggestions must use available local registry/state data via
  public APIs, correct config-entry/device association and explicit user
  confirmation. A complete matching meter identifier may only preselect a
  suggestion. Never automatically persist, poll or fetch provider data again.

## Telegrams and electrical semantics

- Use the actual released parser mappings for every variant in
  `const.DSMR_VERSIONS`; verify version-specific registers and units.
  Do not invent OBIS fields or infer unsupported capabilities.
- Distinguish missing, malformed, nonfinite, zero and nonzero data. Preserve
  native precision; use suggested display precision only for presentation.
  Never reuse a previous live register value when the current snapshot omits it.
- Keep measured RMS current distinct from P/U estimates, directional power
  and cumulative energy. Do not cancel current magnitudes or substitute
  calculated current for native RMS in monitoring.
- Prefer valid native cumulative energy totals. Where supported, sum all
  required tariff registers only if the native total object is absent.
  Preserve separate import/export totals and existing Energy Dashboard behavior.
- Keep reported, energized and explicitly configured phases separate. A zero
  reading or an absent voltage register does not establish physical topology.
- Preserve the Belgian shared and Hungarian individual supervision contracts,
  including version-dependent Belgian deactivation sentinels. Do not apply
  Belgian rules to Hungary.
- Physical main-fuse ratings are separate, explicitly confirmed static
  configuration (#47), not meter measurements. Do not infer them from
  electronic thresholds, instantaneous current, meter identity or topology.
  Automatic physical-rating acquisition is unsupported for the currently
  verified profile/release set (#26); revisit only with documented applicable
  registers and released parser support.
- Reuse the canonical effective-limit resolver for applicable monitoring.
  A valid single source is sufficient; when both exist, use the smaller limit
  and preserve provenance. Never substitute a physical/effective value into
  meter-only supervision entities. Live warnings/load must remain unavailable
  without valid live RMS. Preserve strict overload and configured hysteresis
  semantics; provenance-only changes must not clear an unchanged numerical
  threshold's valid latch.

## Entity identity, metadata and privacy

- Preserve entity keys, unique IDs, translation keys, registry preferences,
  device associations and existing statistics metadata. Use explicit,
  idempotent migrations and regressions for necessary identity changes.
- Use capability-aware entity discovery; do not create phantom or duplicate
  sensors. Disabled source entities must not prevent valid internal calculations.
- Static physical ratings remain independent of meter connectivity. Missing
  live data or disconnect invalidates live measurements, not saved ratings.
- Keep diagnostic redaction in `diagnostics.py` aligned with sensitive fields.
  Never expose real meter identifiers, provider identifiers, credentials or
  personal telegrams in tests, logs or diagnostic output.
- Pair changed behavior with [regression tests](../../tests/AGENTS.md) and
  synchronized user documentation. Follow root latest-release, deprecation
  and CodeRabbit requirements; do not change dependencies out of scope.

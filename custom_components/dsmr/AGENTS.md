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
- Scope the transport stop listener to one reader connection. Release it before
  retry sleep. Core removes a one-time listener before calling it, so shutdown
  and cancellation must not both unsubscribe or close the same transport.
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

## Directional phase power

- For the six existing `instantaneous_active_power_l{1,2,3}_{positive,negative}`
  entities, use only the corresponding directional power register from the
  current entry-owned measurement snapshot. A finite, nonnegative valid zero
  or nonzero power reading remains valid at zero, positive, missing or invalid
  phase voltage. Do not add a voltage gate, threshold, display rounding test,
  cross-direction gate or physical phase-count prerequisite.
- Publish each registered directional phase-power entity on each accepted
  measurement update, including when its own OBIS object is omitted.
  Missing, null, malformed, nonfinite, negative or incorrect-unit power
  becomes `native_value=None` (`unknown`), not stale power or numerical zero.
  Disconnect, no current telegram and the empty reconnect placeholder remain
  `unavailable`; an accepted empty Telegram is not the reconnect placeholder.
  Preserve normal measurement throttling and entry-local lifecycle.
- Validate W/kW and convert valid readings to the registered native power
  unit. Preserve the existing power precision and identity; never invent a
  reading from a unit fallback. Do not fabricate unsupported registers or
  change unrelated derived-current, RMS, cumulative-energy, topology,
  supervision or P1-watchdog behavior.
- For Fluvius 5B 3×230 V (Aron), zero voltage on reference phase L2 and
  meter-generated zero power are not proof of an absent physical phase.
  Landis+Gyr E360 3P and Sagemcom (X)T211 have distinct forced-zero contracts.
  Consult the [Fluvius application note, sections 3.3.1–3.3.2](https://partner.fluvius.be/sites/fluvius/files/2025-12/grid-connections-3-phase-meters-behavior-of-p1values.pdf).
  The released dsmr-parser 1.13.0 mapping lacks grid-configuration OBIS
  1-0:94.32.1; reverify on upgrades. Only authoritative evidence of an
  unsupported/unusable channel justifies channel suppression. Until then,
  preserve reported values and document that forced zeros do not prove
  independent physical measurements. Do not infer topology from voltage,
  model alone, or a zero placeholder.
- Separate UI selection from measurement semantics: use confirmed installed
  phase labels or user-selected dashboard entities, not automatic hiding,
  deletion, disabling or unavailability based on zero voltage. See
  [sensor reference](../../docs/sensors.md#directional-phase-power) and
  [issue #67](https://github.com/HiDiHo01/dsmr/issues/67).

## Calculated phase-current zero-state convention

- Keep P/U estimates separate from reported current. Positive-voltage P/U
  never requires a native current reading. At zero voltage, 0/0 is undefined;
  only the individual calculated phase entity may return a corroborated zero.
- For issue #69, require Dutch DSMR 5 and a current-telegram verified
  AM550-TD2.04 (E0054) identification, with exact finite numeric zero in
  the corresponding V, A, import and export W/kW registers. Do not round,
  use float underflow, reuse values or infer a meter from its protocol alone.
  Other models/profiles, missing identity, invalid data and ambiguous
  Fluvius channels retain prior behavior until independently verified.
- Keep the exception outside the aggregate P/U helper, preserve all topology
  and required-input rules, and do not claim physical zero below meter
  resolution. See [sensor reference](../../docs/sensors.md#phase-current-and-derived-totals).

## Native current total resolution

- Only the three native total keys may use exact integer representation and
  zero suggested decimals for verified DSMR 5 E0054 whole-ampere capability
  (DSMR 5.0.2 §6.12, p. 21, F3(0,0)); never infer from a whole-number sample
  or RMS designation. Keep every other profile, P/U estimate and legacy
  phase sensor unchanged.
- Inspect decoded numeric values before float conversion. Fractional format,
  out-of-format magnitudes or contradictory identity retain decimal precision.
  Share evidence per entry, persist negative evidence only in the existing
  totals' DSMR registry options, and re-establish positive capability on
  reload. Keep missing live inputs unavailable; no stale measurements.
- Before first-telegram discovery in each setup generation, restore sticky
  `decimal_required` evidence from entry-owned native total registry records.
  Reconcile their DSMR-scoped `native_current_resolution` markers to the
  fresh classification (`unknown` or `decimal_required`), not a previous
  `whole` assumption. A late identification must trigger a real registry
  change even when the previous generation used the same positive capability.
- Update the live classification at the accepted snapshot boundary, then
  publish current entity data and synchronize changed markers using
  `EntityRegistry.async_update_entity_options`. Core computes the adjusted
  suggested precision through its sensor registry lifecycle. Do not call
  private Core precision methods, write hard-coded adjusted suggestions,
  replace unrelated domain options or override user precision/units.
  Preserve no-op guards after reconciliation; repeated identical evidence
  must not cause registry mutations. No stale current measurements.
- Positive capability survives a reconnect within the same setup generation,
  but not reload. Negative evidence survives reload when a native total
  registry record exists; no persistence is guaranteed before registration.
  See [sensor reference](../../docs/sensors.md#phase-current-and-derived-totals)
  and [review regression in PR #71](https://github.com/HiDiHo01/dsmr/pull/71#discussion_r4906557421).

## Available current display precision

- All three `available_current_l*` sensors suggest zero decimals in A.
  Preserve unrounded headroom, load, warnings, availability and identities.
- Static suggestions are refreshed by Core when an entity is added, including
  reload and restart. Do not write sensor registry options or add dynamic
  markers for a constant suggestion. Core preserves explicit display and unit
  preferences. Verify both registered suggestions and native values.

## Phase voltage display precision

- Only the existing L1/L2/L3 voltage entities suggest zero decimals for a
  decoded exact numeric zero in V; otherwise suggest the description default
  of one decimal. Inspect the original register with the exact-zero helper,
  never the already rounded native value, a threshold, bool or string zero.
  Keep native values, availability, IDs and other sensor contracts unchanged.
- Reuse the native-resolution domain-scoped registry marker update helper.
  Voltage precision reflects the current accepted snapshot, not sticky
  capability: reconcile to one at setup/disconnect or missing/invalid data,
  then synchronize each existing entry-owned record on accepted updates,
  before first discovery. Initial options cover newly created records.
  Preserve user precision/units and unrelated options; do not create phantom
  voltage sensors or force private Core calls. Repeated same precision is
  a no-op. See [sensor reference](../../docs/sensors.md#phase-voltage-display-precision).

## Current activity phase count

- Keep measured-current, calculated-current and current-activity counts
  distinct. Current activity is informational: either valid positive raw
  RMS or a supported positive P/U estimate counts once per phase. Do not
  reuse it as installed-phase evidence or protection input.
- Require classifiable evidence for all three channels; never omit a missing
  channel to return a partial count. For P/U-capable profiles, an inactive
  result requires exact valid RMS zero and a valid zero estimate (or the
  existing verified all-four-zero exception). Native-only profiles use
  measured evidence and retain their resolution limitation. Preserve the
  Belgian reference-phase restriction. Inspect exact decoded signs before
  float conversion, including negative/positive underflow.
- Register once on the first classifiable complete snapshot, then publish
  invalidation and recovery from accepted telegrams regardless of enabled
  source entities. No historical measurements or new topology inference.
  See [current activity](../../docs/sensors.md#current-activity-phase-count).

## Entity identity, metadata and privacy

- Read `DeviceInfo` attributes directly or call `as_dict()` once when checking
  for unset fields. Mapping methods, indexing and membership on the dataclass
  are deprecated in Core 2026.12.2 and scheduled to break in 2027.12.
- Keep P1 manufacturer evidence separate from protocol and physical model
  evidence. Preserve registry conflicts when upgrading provisional serials.
  See [identification fields](../../docs/sensors.md#identification-fields-available-to-the-integration).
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

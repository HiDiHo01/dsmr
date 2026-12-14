# DSMR test instructions

Scope: tests and fixtures beneath this directory. Read
[AI_POLICY.md](../AI_POLICY.md), [AGENTS.md](../AGENTS.md) and the
[integration instructions](../custom_components/dsmr/AGENTS.md).

- Use pytest, typed test functions and descriptive docstrings. Parameterize
  protocol/behavior matrices using the supported set in
  `custom_components/dsmr/const.py`; keep fixtures focused and deterministic.
- Exercise actual released parser maps with synthetic, specification-faithful
  telegrams, correct CRC and profile-specific encoding. Explicitly document
  when a fixture tests decoded data rather than encrypted transport.
- Cover valid zero, positive, missing, malformed, nonfinite, incorrect-unit
  and unsupported data as applicable. Assert unsupported entities are not
  fabricated and missing data never becomes an invented zero or default.
- Cover setup, late discovery, partial snapshots, option mutation/reload,
  reconnect and unload for lifecycle changes. Test independent entries,
  identity, disabled entities and preserved registry preferences where relevant.
- Use existing real HA/in-memory reader fixtures in `test_phase_count.py`
  for registry-dependent lifecycle regressions. Initialize required HA base
  functionality, entity/device registries and config entries; close tasks,
  transports and HA instances and restore patched context. Do not hide
  fixture failures by catching production exceptions or bypassing validation.
- For physical/electronic limits, assert separate provenance and availability,
  including unchanged static ratings when live thresholds disappear.
  Include threshold boundaries, deactivation, valid idle current and
  hysteresis continuity where applicable.
- For translations, extend the existing catalog parity tests and check
  supported placeholders at their rendering boundary. Do not use parity as
  proof that an unsupported placeholder is valid.
- Use only synthetic/redacted identifiers and provider fixtures. No actual
  account credentials or dependency on external services. Label real hardware,
  persisted restart, browser and live provider tests separately from mocks
  or in-memory fixtures.

## Regression observation boundaries

- Separate entity registration at platform setup from first-telegram and
  late-discovery batches. When diagnostics move to setup, inspect the first
  batch and verify the intended types and unique IDs. Audit every
  `async_add_entities` call across initial reception, partial telegrams,
  disconnect and reconnect; assert that each intended identity is added
  exactly once per platform setup. Adjust only batch-count expectations
  affected by the new registration phase; retain all measurement, discovery
  and throttling assertions. On reload, verify stable registry identities
  rather than requiring the same Python object instances.
- Home Assistant may omit extra state attributes from the published state
  while an entity is unavailable. Verify the supported Core implementation.
  Assert published `state` and `extra_state_attributes` for available
  entities; for unavailable entities, assert the public unavailable state
  and inspect the actual registered platform entity's availability and
  internal `extra_state_attributes` separately. For a missing RMS sample
  with a confirmed rating, verify current and load are `None` while the
  applicable limit is retained. Do not require unavailable HA states to
  expose those attributes, or treat a missing state as an unavailable one.
- Distinguish decoded-object tests, parser-profile tests, dispatcher/latch
  tests and actual HA reader/registry lifecycle tests. A manually populated
  object or an expected state passed into an entity presentation method is
  not proof that the released parser supplies the register or that the
  dispatcher calculates the state. Include unsupported profiles and missing
  registers without manufacturing capabilities.
- For pre-warnings, test each phase's independent latch, exact inclusive
  activation, strict reset below the reset boundary, zero hysteresis,
  missing-current recovery, and known active versus unknown aggregate
  states. Establish an active latch before changing configuration or
  disconnecting, then supply a valid sample in the previous hysteresis
  band after reload/reconnect to prove fresh evaluation. Test actual
  Options Flow validation and persistence, not just direct helper calls.
- Compare unrounded relative load across unequal ratings; use exact ties
  with reversed input ordering and nearly equal values to prove deterministic
  L1–L3 ranking. Verify import/export changes with unchanged measured RMS
  magnitudes, without relying on calculated current or direction cancellation.
  Check missing/invalid samples and unsupported native current independently
  from valid zero.
- For registry tests, resolve actual entities using stable unique IDs and
  assert identity, device, category, enabled defaults and metadata. Preserve
  explicit user disabling, custom names and display preferences across
  reload. Verify that disabling a DSMR measurement entity leaves its accepted
  telegram data usable for internal calculations. Distinguish reload tests from
  a persisted restart in a fresh Home Assistant instance.
- When a regression test fails, preserve the complete existing behavioral
  assertion set. Move assertions to the appropriate public or internal
  boundary rather than deleting them. Document which later scenarios were
  blocked and rerun after the fix.

## Directional phase power regression tests

- Parameterize all six directional keys and all eight released parser
  profiles. Verify real parser capability, CRC/framing and unsupported
  registers; do not manufacture a missing capability.
- Assert both valid zero and valid nonzero power at zero, positive, absent,
  invalid and very small positive voltage. Include Fluvius reference-zero
  cases and do not equate reported placeholders with physical measurements.
- Starting with a valid published value, send a partial accepted telegram
  missing one directional register, then null, malformed, nonfinite,
  negative and wrong-unit samples as applicable. Assert `STATE_UNKNOWN`
  with an available entity and `native_value is None`; require all other
  phases/directions to retain their valid readings. Verify valid zero
  and nonzero recovery and W/kW unit conversion.
- Distinguish an accepted empty Telegram, a disconnected reader and the
  empty reconnect placeholder. Assert `STATE_UNAVAILABLE` only at the
  specified connection boundary for these raw power entities. Use actual HA
  state/registry and reader fixtures for publication regressions, not only
  direct property tests. Cover disabled voltage sources, throttle, reconnect,
  reload, stable registry IDs/metadata and unchanged unrelated entities.
- Keep cumulative totals and derived-sensor required-input availability
  assertions intact; this raw power contract is not permission to change
  their distinct semantics. Record real hardware separately from decoded
  parser and in-memory reader evidence.

## Calculated phase zero regression tests

- Cover all three phases, exact numeric zeros (including signed Decimal
  zero), every missing/invalid/nonzero input, tiny nonzero Decimal values,
  W/kW, identity evidence and all eight actual parser maps. Unknown or
  ambiguous profiles must not acquire the new exception.
- Assert positive-voltage P/U still works without native current and
  aggregate P/U still invalidates a previously required zero-voltage
  phase even when the individual estimate is zero.
- Verify publication, recovery, disabled sources, registry identity and
  lifecycle at the actual reader boundary. Label untested transports or
  physical hardware explicitly.

## Native current resolution regressions

- Verify whole-ampere capability, unknown and fractional values/formats,
  all eight released maps, entry independence, direction and topology,
  exact int versus float representation, and all unchanged P/U metadata.
- At the real HA reader/registry boundary assert default suggestion changes,
  explicit user overrides, reconnect/reload and retained negative evidence.
  Do not assert only the entity property; inspect the stored suggestion.
- Reproduce the stale-marker boundary from PR #71: establish `whole` and
  precision 0; reload; assert saved markers are reset to `unknown` before
  reception; send a complete unidentified first telegram and assert both
  entity and registry suggestions are 3; send a verified telegram and
  assert both are 0. Check native type/value, published state, all three
  registry IDs, device associations, custom display precision and unrelated
  DSMR options. Do not send an identified first telegram as the only reload
  case; that masks the regression.
- Check unchanged repeated telegrams leave registry records unchanged;
  preserve reconnect and fractional contradiction/downgrade assertions,
  including reload with sticky `decimal_required`. Test non-default units
  when changing unit-adjustment logic. Distinguish tested option preservation
  from untested converted-unit behavior, and reload from a true persisted
  process restart. See the [maintainer procedure](../.github/skills/dsmr-maintainer/SKILL.md#validate-native-total-resolution-issue-40).

## Available current display precision regressions

- Cover every supported parser profile, including unavailable headroom, and
  all three phase entities. Assert unrounded fractional headroom and the
  one-decimal load suggestion remain unchanged.
- At the real HA reader/registry boundary, test fresh registration and seed
  the previous suggestion while unloaded. After setup, compare the effective
  registered suggestion, actual rounded presentation and unrounded state;
  preserve explicit user precision, identity and unrelated options.

## Phase voltage precision regressions

- Verify all three phases, exact signed zero, nonzero integral/decimal,
  tiny Decimal values including float underflow, missing/invalid registers
  and wrong units; compare inherited native semantics. Cover the eight
  released maps and do not manufacture unsupported voltage objects.
- Use real HA registry and reader tests for independent mixed transitions,
  initial zero, repeated same precision (registry records unchanged),
  user override and unrelated options, reconnect and reload. Check stored
  suggestions, marker, native state and stable IDs. Do not equate stored
  suggestion with actual browser rendering; check non-default units if
  conversion logic changes.

## Current activity phase count regressions

- Assert the reported RMS 1/0/0 A and approximately 0.293 A L2 estimate
  gives activity 2 with independently corroborated inactive L3; measured
  count remains 1. Cover overlap, direction, all-idle, tiny signed numeric
  samples, incomplete/invalid evidence and actual parser profile maps.
- Never count a missing or ambiguous channel as inactive. Test Belgian
  reference-zero and native-only limitations; use current telegrams only.
- Snapshot mutable entity batches when observing mock registration calls; later
  discovery extends the initial list. Include raw registers needed for disabled-source
  assertions in the first telegram without making incomplete activity classifiable.
- Exercise late discovery, no duplicates, disabled sources, stable identity,
  throttle, disconnect/reload and real reader publication. Label hardware,
  encrypted transport, independent entries and restart evidence separately.

## Synthetic provider tests

- To test provider discovery end to end, use the real HA loader, config
  entries, device and entity registries, states and DSMR Options Flow. Keep
  the provider offline. Assert each eligible entry reaches
  `ConfigEntryState.LOADED` before registering its synthetic sensors.
  Mocked suggestions cover flow logic only.
- Isolate temporary imports and flow registrations. On success and failure,
  remove fixture-created bindings and restore any previous values. See the
  [setup and teardown procedure](../.github/skills/dsmr-maintainer/SKILL.md#diagnose-synthetic-provider-setup).
- With two Mijn Liander entries, verify the renamed capacity sensor still
  belongs to the intended entry and electricity device. Exclude disabled
  provider sensors, unrelated states and conflicting same-device phase counts.
- Only a unique full Dutch meter-number match may preselect a source. Test
  the same number on two sources, one in plain text and one in ASCII hex.
  Require explicit selection in that case. At confirmation, a changed capacity
  requires fresh consent. A changed meter, provider entry or device requires
  reselection without a default if eligible sources remain. Verify cancellation
  and stale submissions leave options intact.
- Confirm an explicit phase and rating. Change the provider state and prove
  the new suggestion is visible while the confirmed limit stays unchanged.
  Unload the providers and reload DSMR. Compare all saved options against
  the expected normalized ratings, provenance and unrelated settings.
  Check that no provider identifiers were saved and manual setup remains
  available.

## Persisted restart tests

- Start and stop two HA instances in separate event loops with the same
  temporary config directory. Let Core write and load the config entry and
  registries. Pass only scalar identities across boots for comparison.
- Check the confirmed options and registry preferences before sending data.
  Distinguish disabled entities with no state, HA's unavailable placeholders
  for undiscovered sensors and active monitoring entities waiting for data.
  Verify that a fresh reading replaces old measurements and warning history.
  See the [restart procedure](../.github/skills/dsmr-maintainer/SKILL.md#verify-a-persisted-restart).

## Required checks

Before editing, apply the root [pre-PR quality gate](../AGENTS.md#mandatory-pre-pr-quality-gate).
Search all test modules for the changed entity keys, class/helper names,
metadata properties and old expected values, including parameter tables and
indirect consumers. PR #76 demonstrated that a correct zero-decimal headroom
suggestion still failed seven cases in `test_pre_warning.py` because its
parameter table expected three decimals. Change only that intended metadata
expectation; retain ranking, native value, availability and identity checks.


Run a targeted test module first, then the existing full CI commands from
the repository root using the configured test environment:

```bash
PYTHONPATH=custom_components python -m pytest tests/test_connection.py
ruff check .
python -m pip check
PYTHONPATH=custom_components python -m pytest -W default::DeprecationWarning -W default::PendingDeprecationWarning
```

The targeted module is an example; choose the affected tests. Verify actual
installed Python, HA and parser versions and preserve warning visibility.
Follow the root deprecation rules. Do not remove assertions, skip failing
cases or suppress warnings to obtain a green result. Report local and remote
results independently, including exact counts and unexecuted checks.

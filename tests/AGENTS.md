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

## Required checks

Run a targeted test module first, then the existing full CI commands from
the repository root using the configured test environment:

```bash
PYTHONPATH=custom_components python -m pytest tests/test_connection.py
ruff check .
PYTHONPATH=custom_components python -m pytest
```

The targeted module is an example; choose the affected tests. Verify actual
installed Python, HA and parser versions and preserve warning visibility.
Follow the root deprecation rules. Do not remove assertions, skip failing
cases or suppress warnings to obtain a green result. Report local and remote
results independently, including exact counts and unexecuted checks.

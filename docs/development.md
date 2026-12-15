# Development guide

This document describes the local workflow for changes to the DSMR Home
Assistant integration. The repository's [AI policy](../AI_POLICY.md) and
[engineering guidance](../AGENTS.md) are authoritative when contributing.

## Repository layout

```text
.
├── .github/
│   ├── skills/
│   │   └── dsmr-maintainer/
│   │       └── SKILL.md
│   └── workflows/
│       └── tests.yml
├── custom_components/
│   └── dsmr/
│       ├── translations/
│       ├── __init__.py
│       ├── config_flow.py
│       ├── const.py
│       ├── diagnostics.py
│       ├── manifest.json
│       └── sensor.py
├── docs/
├── tests/
├── AGENTS.md
├── AI_POLICY.md
├── home-assistant.md
├── pyproject.toml
└── requirements_test.txt
```

## Requirements and dependency source

The integration manifest declares the minimum runtime parser dependency:

```json
"requirements": ["dsmr-parser>=1.13.0"]
```

The test requirements pin `dsmr-parser==1.13.0` to validate that minimum. The [1.13.0 release](https://github.com/ndokter/dsmr_parser/blob/v1.13.0/CHANGELOG.rst) adds optional `Telegram.p1_identification` without changing the register maps or dependency requirements. Home Assistant 2026.12.2 and Python 3.14.10 were tested with serialx 1.15.1 and dlms_cosem 21.3.2 in [CI](https://github.com/HiDiHo01/dsmr/actions/runs/49036682134/job/150833090382): 363 tests passed, Ruff passed, five existing upstream deprecation warnings (see [#43](https://github.com/HiDiHo01/dsmr/issues/43)). This is historical CI evidence; the minimum supported Core is now 2026.12.2.

Check the actual resolved versions in an activated development environment:

```bash
python -m pip show dsmr-parser homeassistant serialx dlms_cosem
python -m pip check
```

Do not override Home Assistant's dependency constraints or upgrade transitive dependencies independently merely to match a newer parser release.

When changing parser usage:

1. Verify the public API and behavior against the pinned test parser release.
2. Add parser-facing tests using synthetic telegram data.
3. Do not rely on undocumented fields, guessed identifiers, or runtime external
   identification lookups. A separately approved offline mapping must validate
   the complete identifier and document independently checked type-code sources.
4. Update the manifest only when the required parser release is available and
   the integration has been tested against it.
5. Keep diagnostics redaction aligned with any new identifying parser fields.

Home Assistant Core 2026.12.2 is the minimum supported version, declared in
root `hacs.json` and `requirements_test.txt`. Earlier versions are unsupported.
CI validates the minimum and the latest stable Core. Keep these declarations
aligned when a maintainer approves a new baseline.

## Set up a local environment

Use a virtual environment and install the repository's test requirements:

```bash
python -m venv .venv
```

Activate the environment using the command appropriate for your operating
system, then run:

```bash
python -m pip install --upgrade pip
python -m pip install -r requirements_test.txt
```

The CI workflow currently runs on Python 3.14. That is the CI interpreter
version, not a declaration of the integration's minimum supported Python
version.

## DSMR smoke test

GitHub Actions runs **DSMR smoke test** when a pull request opens, reopens
or receives new commits, and on pushes to `main`. Both Core targets use the
same test. Run it locally from the repository root with the following command.

```bash
PYTHONPATH=custom_components python -m pytest -v -W default::DeprecationWarning -W default::PendingDeprecationWarning tests/test_phase_count.py::test_dsmr_smoke
```

Each of the eight configured DSMR profiles runs over in-memory serial and
TCP readers. Core starts before entry setup. A synthetic telegram publishes
0.100 kW. Reload must close the original reader once, reset connectivity
and accept 0.250 kW on the same entity and device. Core shutdown must finish
the second reader and close its transport once. Errors logged during the
scenario fail the test, including errors that Core catches internally.

The parser uses each profile's checksum setting. These tests exercise decoded
input without physical hardware or encrypted transport. The full suite retains
the smoke cases and separate RFXTRX coverage. Each scenario has a 30-second
timeout and the Actions step has a two-minute limit. A failed smoke step
fails its job. After successful dependency installation, Ruff and the full
suite still run unless the job is cancelled.

## Run quality checks

The commands below match `.github/workflows/tests.yml` and
`pyproject.toml`:

```bash
python -m pip check
ruff check .
PYTHONPATH=custom_components python -m pytest -W default::DeprecationWarning -W default::PendingDeprecationWarning
```

Run the narrowest relevant test module while iterating, for example:

```bash
PYTHONPATH=custom_components python -m pytest tests/test_sensor.py
```

Run the complete test suite and Ruff before submitting a change. Report failed
and skipped checks accurately. A local pass does not imply that GitHub Actions
has passed.

## Change workflow

1. Read `AI_POLICY.md`, root `AGENTS.md`, and every applicable nested `AGENTS.md` listed in the [directory-specific guidance](../AGENTS.md#directory-specific-guidance).
2. Inspect the implementation, tests, translations, and relevant workflows.
3. Identify the affected DSMR variants and the exact parser objects involved.
4. Make the smallest change that preserves existing entity identity and
   config-entry lifecycle behavior.
5. Add regression tests for valid, zero, missing, malformed, and version-specific
   telegram values as applicable.
6. Update `strings.json` and every maintained translation when user-facing
   names or config-flow text changes.
7. Apply [mandatory knowledge capture](../AGENTS.md#mandatory-knowledge-capture-and-documentation-maintenance):
   preserve verified lessons, update applicable engineering rules and the
   maintainer skill, and synchronize relevant user/developer documentation.
   If no update is warranted or edits are outside the authorized scope,
   record that disposition.
8. Run Ruff and the complete pytest suite.
9. Inspect the final diff for unrelated changes, secrets, identifying meter
   data, generated files, and inconsistent rules, procedures or documentation.
10. Reconcile related issues using the
    [mandatory issue lifecycle](../AGENTS.md#mandatory-issue-updates-and-completion-closure).
    Close completed issues when the accepted requirements are fully verified
    and the standing authorization in AI_POLICY.md applies. Leave incomplete
    issues open with their precise remaining acceptance criteria.
11. Refresh the permanent [issue overview #72](https://github.com/HiDiHo01/dsmr/issues/72)
    in place according to the [overview rule](../AGENTS.md#mandatory-permanent-issue-overview).
    Keep it open and exclude it from work counts. Respect the read-only
    and comment-only boundaries; report stale or inaccessible evidence.
12. Report knowledge capture, exact-head validation, issue disposition,
    overview refresh and outstanding gaps.

## Home Assistant lifecycle

The config entry owns its runtime state. Reader tasks, transports, listeners,
and callbacks must be cleaned up on unload and shutdown. Preserve cancellation
semantics and do not introduce blocking I/O in the event loop.

The sensor platform discovers entities from the first received telegram.
Preserve the distinction between an absent OBIS object, an invalid value, a
valid zero, and a valid non-zero measurement.

Before changing entity keys, unique IDs, or M-Bus device association, read the
[identity and migration guidance](../home-assistant.md#stable-entity-and-device-identity)
and add migration tests where required.

## Measurement-state review

For raw directional phase power, follow the
[Home Assistant availability rule](https://contributors.home-assistant.io/core/quality-scale/entity-unavailable/)
and the [sensor contract](sensors.md#directional-phase-power).
Review register capability separately from transport availability and raw
value validity. A valid zero is numerical; an omitted or invalid individual
power value in an accepted snapshot is unknown; connection loss is
unavailable. Never use another register's zero or a rounded display value
to hide a valid measurement. Required-input contracts for cumulative totals
and calculated sensors remain distinct.

Use the [regression rules](../tests/AGENTS.md#directional-phase-power-regression-tests)
and [maintainer procedure](../.github/skills/dsmr-maintainer/SKILL.md#validate-raw-directional-power-availability-issue-67).
Check the actual released profile maps and regional measurement semantics
before changing availability. Document protocol limitations and record
hardware acceptance separately from CI evidence.

## Capability-dependent sensor metadata review

Review both the runtime classification and the registry lifecycle before
changing a display suggestion. In Core 2026.12.2, see
[`SensorEntity.async_internal_added_to_hass` and `async_registry_entry_updated`](https://github.com/home-assistant/core/blob/2026.12.2/homeassistant/components/sensor/entity.py).
Core refreshes its adjusted stored suggestion on entity addition and
registry updates. A change to an integration property alone does not ensure
that the stored suggestion is refreshed.

The [PR #71 finding](https://github.com/HiDiHo01/dsmr/pull/71#discussion_r4906557421)
illustrates the danger of a persisted positive marker surviving into a
fresh unknown setup generation. Restore negative evidence, reconcile the
integration-owned marker before discovery, update live evidence at the
accepted-telegram boundary, then publish and synchronize using the public
registry option API. Keep user-owned options intact.

Run the targeted real-HA reader/registry regression:

```bash
PYTHONPATH=custom_components python -m pytest tests/test_phase_count.py -k native_total_resolution_registry_lifecycle -W default::DeprecationWarning -W default::PendingDeprecationWarning
```

Check the actual registered suggestion as well as native values and
published states; retain all old lifecycle assertions. See the
[maintainer procedure](../.github/skills/dsmr-maintainer/SKILL.md#validate-native-total-resolution-issue-40)
and [regression rules](../tests/AGENTS.md#native-current-resolution-regressions).
Then run the full quality checks above. Record exact-head CI evidence,
untested unit conversions, hardware and persisted-process restart separately.

## Tests and fixtures

Tests must not contain real meter serial numbers, equipment identifiers,
addresses, or complete personal telegrams. Use synthetic values that cannot be
mistaken for actual customer identifiers.

Prefer focused fixtures that demonstrate the exact parser behavior under test.
Do not assume that a parser object exists for every DSMR version; verify the
exact dependency release and telegram format first.

## Pull requests

A pull request should describe:

- The user-visible problem and the intended behavior.
- Supported DSMR variants and any parser dependency implications.
- Entity/device identity or migration impact.
- Tests and quality checks actually run.
- Any known limitations or follow-up work.

Keep changes focused. Do not merge a pull request without explicit
authorization. Use non-closing issue references while acceptance may remain
open after merge. Update and close fully completed related issues under the
[mandatory issue lifecycle](../AGENTS.md#mandatory-issue-updates-and-completion-closure)
and the standing authorization in [AI_POLICY.md](../AI_POLICY.md).


### Structured P1 manufacturer identification (issue #77)

The optional parser 1.13.0 `Telegram.p1_identification` provides a manufacturer code independently of the equipment serial. The [DLMS UA FLAG ID rules](https://www.dlms.com/flag-id/) define case-insensitive manufacturer codes; the [AM550 certificate](https://www.dlms.com/DataExchange/certificate/pdf/DLMS-UA-2642-Product-Certificate-AM550-TDy.2.pdf) documents ISK as Iskraemeco. Only this verified code is mapped. Unknown codes and opaque identification suffixes are not interpreted as model names, serials or firmware. Existing equipment-type recognition and registry conflicts take precedence; no changes to measurement calculations or M-Bus identity. Raw headers and suffixes are not persisted or logged. The maintainer's reported physical parser test covered 32/32 OBIS registers, P1 identification and CRC, not the registry lifecycle.

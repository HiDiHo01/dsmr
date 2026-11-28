# Repository instructions

These instructions apply to the entire `HiDiHo01/dsmr` repository. Read this file and `AI_POLICY.md` before making changes. `AI_POLICY.md` defines the mandatory policy for AI-assisted work; this file defines the repository's engineering workflow and conventions.

## Repository overview

This repository contains the Home Assistant DSMR Smart Meter integration. The integration code is currently maintained at the repository root:

- `__init__.py`: config-entry setup, unload, runtime state, and entity migrations.
- `config_flow.py`: serial/network configuration and connection validation.
- `const.py`: integration constants and supported DSMR versions.
- `sensor.py`: DSMR telegram handling and sensor entities.
- `strings.json`, `translations/`: config-flow and entity translations.
- `manifest.json`: Home Assistant integration metadata and dependencies.

Do not assume that conventional directories such as `custom_components/dsmr/`, `tests/`, or a particular build configuration exist. Inspect the current tree before relying on paths, tooling, or test commands.

## Required workflow

1. Read `AI_POLICY.md`, this file, and any additional applicable instruction files in directories being changed.
2. Inspect the relevant implementation, callers, translations, tests, manifest, and dependency constraints before editing.
3. Verify behavior against the actual DSMR protocol/version support and current Home Assistant APIs. Do not infer protocol behavior from sensor names alone.
4. Make the smallest change that fully addresses the request. Preserve existing behavior and compatibility unless the task explicitly requires a breaking change.
5. Add or update focused tests for behavior changes. Follow the test framework and conventions actually present in the repository; do not invent commands or claim tests exist when they do not.
6. Update translations and documentation when user-visible behavior changes.
7. Review the final diff for unrelated changes, generated files, secrets, accidental compatibility changes, and inconsistent translations.
8. Run all relevant checks that are available and report exact commands and results. Clearly identify checks that could not be run.

## Python conventions

- Follow the Python versions supported by the targeted Home Assistant release and the project's declared dependency constraints. Use modern syntax supported by that range; do not raise the minimum Python version without an explicit compatibility decision.
- Use type hints for functions, methods, and important attributes. Prefer built-in `list`, `dict`, `set`, and `tuple` types over legacy `typing.List` and `typing.Dict`.
- Add meaningful docstrings to modules, classes, functions, and methods. Internal methods used only within a class must start with an underscore.
- Use consistent `snake_case` for variables and functions, and descriptive names for public APIs.
- Keep two blank lines before top-level function and class definitions.
- Prefer precise types and `object` over `Any` where practical. Do not weaken typing merely to silence a checker.
- Avoid shadowing parameters or names from an outer scope.
- Validate external and user-provided input at the boundary and raise or report actionable errors.
- Use timezone-aware datetimes. Prefer `datetime.now(timezone.utc)` over naive UTC helpers.
- Use lazy percent-style logging: `LOGGER.debug("Value: %s", value)`, not f-strings in logging calls.
- Handle exceptions narrowly and consistently. Do not swallow unexpected exceptions.
- Keep functions maintainable; target Cognitive Complexity of 15 or less for changed functions.
- Preserve the repository's established formatting and lint conventions. If configuration is absent, do not claim a formatter or linter is configured.

## Home Assistant integration requirements

- Use supported Home Assistant APIs for the minimum supported Home Assistant version. Verify API changes in official developer documentation and release notes when compatibility is relevant.
- Preserve config-entry lifecycle correctness: setup, unload, reload, cancellation, task cleanup, and listener cleanup.
- Do not perform blocking I/O on the event loop. Use Home Assistant executor helpers for unavoidable blocking operations and appropriate asynchronous APIs for network operations.
- Keep entity `unique_id` values stable. Treat changes to unique IDs, config-entry data, or stored state as migrations requiring explicit compatibility handling.
- Set entity device information, device class, state class, native unit, availability, and entity category consistently with the underlying measurement.
- For cumulative energy sensors, preserve monotonic statistics semantics where applicable. Do not silently convert missing or invalid meter readings to zero.
- Keep import and export measurements separate. Prefer native cumulative DSMR registers when present; only derive totals from the applicable tariff registers when the native total is absent. Never double-count native totals and tariff registers.
- Respect DSMR-version-specific OBIS/register availability. In particular, do not assume all meters expose the same number of tariff registers.
- Keep sensor precision/display metadata separate from the underlying measurement and recorder statistics.
- Keep entity names and config-flow strings translatable. Update `strings.json` and the relevant maintained translations consistently; do not delete unrelated translations.
- Diagnostics must not expose credentials, personal data, meter identifiers, or other unnecessary identifying information.

## Dependencies, metadata, and automation

- Keep `manifest.json` requirements pinned or bounded according to the project's dependency policy and verify compatibility before changing them.
- Do not add dependencies for functionality already provided by Home Assistant or the Python standard library without a clear technical reason.
- When adding or changing GitHub Actions, pin every action to a verified full immutable commit SHA. A version comment may be added only after verifying that the SHA corresponds to that release.
- Do not add workflows, tooling configuration, or generated artifacts unrelated to the requested change.

## Tests and quality checks

- Inspect the repository for its actual tests and quality configuration before selecting commands.
- For sensor changes, cover supported DSMR versions, missing/invalid register values, import/export separation, availability, units, state classes, and entity identity as relevant.
- For config-flow changes, cover valid and invalid input, connection failures, duplicate configuration, and cleanup paths as relevant.
- Run focused tests first, then the broader configured test/lint/type-check suite where feasible.
- If no tests or quality tooling are present, state that explicitly rather than reporting a pass.

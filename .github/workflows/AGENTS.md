# GitHub Actions instructions

Scope: workflows in this directory. Read the root
[AI policy](../../AI_POLICY.md) and [engineering guidance](../../AGENTS.md).

- Inspect actual workflow triggers, dependencies, permissions and branch
  behavior before editing. Preserve the existing pull-request/main validation
  coverage unless a scope change is explicitly approved.
- Pin external actions to verified full immutable commit SHAs. If a version
  comment is present, verify it matches that SHA; never rely on a mutable tag.
- Use least-privilege permissions. Treat PR data, artifacts, branch names and
  expressions as untrusted. Do not execute untrusted PR code with privileged
  credentials or expose secrets through output or caches. Review trigger and
  checkout trust boundaries before introducing privileged events.
- Keep CI and `requirements_test.txt` aligned with the root latest-stable
  validation policy and Home Assistant dependency constraints. Use the
  configured interpreter; a CI version is not a minimum support claim.
  Do not bypass dependency resolution or hide incompatible releases.
- Run the [DSMR smoke test](../../docs/development.md#dsmr-smoke-test) on
  pull requests and pushes to `main` for both Core targets. Keep its failure
  visible and preserve the separate Ruff and full-suite results.
- Preserve Ruff and full pytest execution and visible warnings. Inspect
  resolved dependency versions, actual job logs and step conclusions.
  Do not weaken assertions, permissions, checks or warning reporting to
  manufacture a successful result.
- Validate modified YAML and referenced action versions; verify the exact
  PR head's workflow outcome. Report pending, skipped, failed or unavailable
  checks accurately. Keep workflow changes separate from unrelated runtime
  refactors and request CodeRabbit according to the root rules.

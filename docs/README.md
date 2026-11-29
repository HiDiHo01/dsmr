# DSMR documentation

This directory contains focused documentation for users and contributors. The
repository root [README](../README.md) remains the installation and user-facing
overview.

## User documentation

- [Sensor reference](sensors.md) — entity groups, cumulative energy semantics,
  diagnostics, and Energy Dashboard guidance.

## Developer documentation

- [Development guide](development.md) — repository layout, local checks, and
  contribution workflow.
- [Home Assistant integration guide](../home-assistant.md) — runtime lifecycle,
  config flow, entity identity, parser integration, and architectural contracts.
- [Repository guidance](../AGENTS.md) — engineering standards and validation.
- [AI policy](../AI_POLICY.md) — authoritative rules for AI-assisted changes.

## AI coding skill

The repository-specific [DSMR maintainer skill](../.github/skills/dsmr-maintainer/SKILL.md)
provides task-specific instructions for AI coding agents. It supplements, and
does not override, `AI_POLICY.md` or `AGENTS.md`.

## Documentation maintenance

Treat the implementation as the source of truth. When changing entity behavior,
configuration, parser requirements, or lifecycle behavior, update the relevant
documentation in the same change. Avoid copying long sections between the root
README and this directory; link to the canonical explanation instead.

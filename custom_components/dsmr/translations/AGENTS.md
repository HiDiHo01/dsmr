# DSMR translation instructions

Scope: this directory; also apply when changing ../strings.json.
Read the [AI policy](../../../AI_POLICY.md), [root guidance](../../../AGENTS.md)
and [integration guidance](../AGENTS.md). Use ../strings.json as the
canonical source structure.

- Inventory every maintained JSON catalog in this directory; do not hardcode
  a locale count or update only English and Dutch. Update affected keys in
  the source and all maintained catalogs together.
- Preserve existing translation keys and entity identifiers. Translate
  display text, not stable keys, enum values, units, OBIS codes, or identifiers.
  Follow the locale's established wording and terminology.
- Preserve legitimate format placeholders exactly where the consumer supplies
  them. Verify the actual HA API/frontend call site, not just placeholder
  parity. Entity-name placeholders and state-attribute labels have different
  rendering contracts.
- State-attribute names must be fixed localized labels unless the exact
  supported frontend supplies the documented placeholder. Never copy
  `{measurement_type}` from entity names into attribute labels. Preserve
  legitimate entity-name placeholders.
- Keep changed JSON valid UTF-8, without duplicate keys, accidental empty
  labels or unrelated formatting churn. Do not remove unrelated locale keys
  or replace untranslated content with guessed text.
- Extend `tests/test_options_translations.py` as appropriate to validate
  affected keys, nonempty labels, placeholder contracts and locale parity.
  Compare the intended diff across every catalog and run the root quality
  checks. Report browser/native-speaker validation separately; parsing JSON
  alone does not establish translation correctness.

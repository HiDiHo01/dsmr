# Sensor reference

The DSMR integration creates Home Assistant entities from the OBIS objects
present in received telegrams. The selected DSMR variant can restrict which
registers are supported. Consequently, no installation is guaranteed to expose
every entity described here.

The authoritative entity keys, OBIS references, metadata, and version
restrictions are defined in
[`custom_components/dsmr/sensor.py](../custom_components/dsmr/sensor.py).

## Electricity

| Entity group | Meaning | Typical unit |
| --- | --- | --- |
| Current electricity usage | Instantaneous power imported from the grid | W |
| Current electricity delivery | Instantaneous power exported to the grid | W |
| Active tariff | Current tariff indicator | — |
| Electricity used tariff 1–4 | Cumulative imported energy by tariff | kWh |
| Electricity delivered tariff 1–4 | Cumulative exported energy by tariff | kWh |
| Energy consumption (total) | Canonical cumulative import | kWh |
| Energy production (total) | Canonical cumulative export | kWh |
| Net electricity balance | Informational import minus export balance | kWh |

The tariff 3 and tariff 4 entities are restricted to the variants that provide
those registers. Some variants provide native cumulative total registers.

### Canonical import and export totals

The integration exposes one canonical import total and one canonical export
total per electricity meter. Each direction is calculated independently.

The selection rules are:

1. Use the native total register when its OBIS object is present.
2. When the native register is absent, use tariff aggregation only for a DSMR
   variant with an explicitly supported fallback.
3. Require every tariff register applicable to that variant. A missing, malformed,
   or non-finite value makes the calculated total unavailable.
4. A valid zero is a valid reading; it must not be confused with a missing value.
5. If a native total object exists but its value is invalid, do not silently
   replace it with a calculated tariff total.

| DSMR variant | Tariffs used when a fallback is supported | Total behavior |
| --- | --- | --- |
| `2.2`, `4`, `5`, `5B` | 1 + 2 | Sum tariff registers |
| `5L` | 1 + 2 | Native total when present; otherwise sum tariffs |
| `5EONHU` | 1 + 2 + 3 + 4 | Native total when present; otherwise sum tariffs |
| `5S`, `Q3D` | — | Native total register |

This mapping must be kept synchronized with
[`ELECTRICITY_TARIFF_COUNT_BY_DSMR_VERSION](../custom_components/dsmr/sensor.py)
and the total-register entity descriptions. Tests should cover native totals,
fallback totals, missing tariff values, invalid values, and valid zero values.

### Home Assistant Energy Dashboard

Use the cumulative sensors, not instantaneous power or the net balance:

- **Grid consumption:** Energy consumption (total).
- **Return to grid:** Energy production (total), when the installation exports
  electricity.

Import and export must remain separate Energy Dashboard sources. Do not select
the net electricity balance as either source. See the
[Home Assistant Energy documentation](https://www.home-assistant.io/docs/energy/).

## Gas, water, and heat

The integration recognizes M-Bus device types for gas, heat, and water. A
compatible device is represented separately from the electricity meter when
its telegram data provides the required channel/device information.

Depending on the meter and DSMR variant, entities can include:

- Cumulative gas consumption.
- Cumulative water consumption.
- Cumulative heat energy.

M-Bus discovery and entity availability depend on the actual telegram. Do not
assume that every P1 installation has all three types of secondary meter.

## Diagnostic entities

Diagnostic entities are optional and many are disabled by default. Depending on
the meter and telegram, they can include:

- Voltage, current, and instantaneous active power per phase.
- Short and long power-failure counters.
- Voltage sag and swell counters per phase.
- Meter thresholds and maximum demand information.
- Frequency and power-factor measurements.
- Meter text messages and the telegram timestamp.

Display precision is presentation metadata. It must not be used to round or
otherwise modify the raw measurement. In particular, preserve fractional
power-factor readings and use the precision declared by each sensor description.

The timestamp and text-message entities have different semantics from numeric
diagnostics and must not be treated as ordinary integer-valued diagnostic
measurements.

## Entity metadata and history

When adding or changing a sensor, verify all of the following against the
meaning of the OBIS register:

- Device class and state class.
- Unit and any conversion applied to the parser value.
- Availability when the OBIS object is absent or invalid.
- Whether zero is a valid reading.
- Suggested display precision.
- Default enabled/disabled state and entity category.
- Stable entity key, translation key, and unique ID.

Cumulative energy and volume sensors must preserve their cumulative semantics.
Never replace missing or invalid values with zero, and do not change a
`total_increasing` sensor into a measurement sensor merely to work around
statistics behavior.

## Device identity

Electricity and M-Bus devices have distinct device associations. M-Bus entity
identity and migration rules are compatibility-sensitive; see the
[Home Assistant integration guide](../home-assistant.md#stable-entity-and-device-identity)
before changing entity keys, unique IDs, or device identifiers.

Diagnostics must redact configured meter identifiers and equipment identifiers.
Do not include real meter identifiers or complete unredacted telegrams in
documentation, test fixtures, examples, or issue reports.

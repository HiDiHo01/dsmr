# Home Assistant integration guide

This document describes the Home Assistant-specific architecture and engineering
contracts of the DSMR integration. It complements `AGENTS.md`:

- `AI_POLICY.md` defines the policy and authorization boundaries for AI-assisted work.
- `AGENTS.md` defines the repository-wide development workflow and quality standards.
- This document describes the integration's Home Assistant behavior, data model, and
  compatibility requirements.

The implementation is the source of truth for current behavior. Update this document
when an intentional architectural or behavioral change is made.

## Integration overview

The integration is a local-push hub named **DSMR Smart Meter**, with domain
`dsmr`. It receives DSMR telegrams through a serial P1 connection or a TCP
connection and exposes their measurements as Home Assistant sensor entities.

The current manifest declares:

- Integration type: `hub`
- IoT class: `local_push`
- Config flow: enabled
- Sensor and binary sensor platforms share the sensor-owned reader
- Parser dependency: `dsmr-parser>=1.13.0` (test pin `==1.13.0`)

The integration reads the optional `Telegram.p1_identification.manufacturer_code`
from parser 1.13.0. The documented `ISK` code can fill a missing electricity
device manufacturer independently of the serial. The protocol version comes
from its own register. A matching header allows later protocol updates and
the verified E0054 upgrade of an observed provisional serial. Conflicting
registry metadata remains protected. Raw headers and opaque suffixes stay
out of the registry and diagnostics. See [device identity](docs/sensors.md#device-identity).

Do not infer supported Home Assistant or Python versions from the integration
version. Use the repository metadata and the CI matrix when available.

## Data flow and runtime lifecycle

The runtime data path is:

1. The config flow collects the connection settings and DSMR version.
2. The integration creates a serial or TCP DSMR reader using `dsmr-parser`.
3. Each received telegram updates the runtime state and existing sensor entities.
4. The first valid telegram is used to discover which OBIS objects are actually
   present and to create the corresponding entities.
5. The sensor platform publishes state changes to Home Assistant.

`DsmrState` is stored in `ConfigEntry.runtime_data`. It holds the active reader
task and the latest telegram. Keep runtime state attached to the config entry;
do not introduce module-level mutable state for individual meters.

### Setup and unload

During `async_setup_entry`, the integration migrates legacy entity registry
unique IDs, initializes runtime data, forwards the sensor platform, and registers
the options update listener.

During unload, cancel and await the reconnect task before unloading platforms.
Any added listener, task, transport, or other resource must be tied to the config
entry lifecycle and cleaned up on unload and Home Assistant shutdown.

The serial/TCP reader runs as an asynchronous task. On connection errors or an
unexpected disconnect, entities are marked unavailable and the reader retries
after the configured reconnect delay. Preserve cancellation handling: unloading
or stopping Home Assistant must not leave a reader task or transport running.

Each connection owns its transport and one-time stop listener. A disconnect
removes that listener before the 30-second retry delay. During the delay only
the entry-level stop handler needs to cancel the reader. On active unload,
the reader detaches its listener, closes the transport and waits for closure.
On Core shutdown the one-time callback handles closure and the cancelled
reader waits for it without closing the transport again.

The sensor update throttle is configured by the `time_between_update` option.
Its default is 30 seconds. A value of zero disables the minimum interval; do not
silently replace a user-selected value with another interval.

The entry-owned P1 connectivity watchdog checks for a populated register in
each parser-accepted telegram before this throttle. It inspects nested M-Bus
and peak readings and accepts numeric zero. A telegram with only missing
values leaves the watchdog unchanged and still follows the normal measurement
update path. The monotonic 120-second deadline uses a
single event-loop timer and a separate dispatcher signal for liveness changes.
Disconnect, reader termination, unload and shutdown invalidate the timer.
The binary sensor reads the current entry generation at setup, even when
reception starts first; it never restores an old ON state. See
[P1 connectivity](docs/sensors.md#p1-connectivity).

## Configuration flow and connection behavior

The config flow supports two connection types:

- **Serial:** select a detected serial port or enter its path manually.
- **Network:** enter a host and TCP port.

The user must select the DSMR version. The currently supported version identifiers
are:

`2.2`, `4`, `5`, `5B`, `5L`, `5S`, `Q3D`, and `5EONHU`.

The config flow validates the connection by waiting for a telegram. The current
validation timeout is 30 seconds. It tries the regular DSMR protocol first and
falls back to the RFXtrx protocol when the regular protocol cannot communicate.
Do not broaden that fallback to unrelated connection errors without evidence that
the selected protocol is the cause.

There is an important `5S` exception: Swedish meters do not provide the usual
equipment identifier, so the connection callback accepts a telegram containing
`P1_MESSAGE_TIMESTAMP` instead. The subsequent missing-equipment-identifier
check also exempts `5S`. Because the reader's timeout path closes the transport
and returns success even when no telegram was received, a `5S` config flow can
therefore complete without confirming telegram receipt. A successful `5S`
setup alone is not proof that the meter has delivered a telegram; when sensors
remain empty or unavailable, verify that telegrams are arriving on the selected
serial port or TCP endpoint.

The serial port discovery and path lookup must remain outside the event loop when
they perform blocking operating-system calls. Use Home Assistant's executor
helpers for such operations.

The options flow currently exposes the minimum interval between entity updates.
Add new options through the config-entry options flow, provide defaults for
existing entries, and reload the entry through its update listener when an option
changes.

## Sensor discovery and entity model

`sensor.py` contains the sensor descriptions and is the source of truth for
entity metadata. Each description defines the OBIS reference, stable entity key,
translation key, device class, state class, unit-related behavior, and optional
DSMR-version restrictions.

Static physical-connection diagnostics are created at sensor-platform setup from validated entry options and existing registry identities, independently of the reader and first telegram. Options changes reload the entry; clearing configuration leaves previously registered static entities unavailable. See [physical connection configuration](docs/sensors.md#physical-connection-configuration).

The two protocol diagnostics are registered during sensor setup. The configured profile is static for that setup generation; the detected version follows the same accepted-telegram and disconnect path as other measurements, with no separate listener or polling. See [protocol version diagnostics](docs/sensors.md#protocol-version-diagnostics).

Most live entities are created only when:

- The selected DSMR version is allowed by the description, when a version
  restriction is defined; and
- The received telegram contains the required OBIS object.

Canonical electricity import/export totals are the exception: the integration
creates one total when a native total register is present, or a tariff-based
fallback for supported versions when that register is absent. A fallback remains
unavailable until every applicable tariff value is present and valid.

The six directional phase power entities retain valid readings independently
of phase voltage. Each accepted measurement snapshot publishes their current
value, including `None` for missing or invalid power; the reader's disconnect
and empty reconnect placeholder are unavailable. The regular measurement
throttle and stable identities are retained. See
[directional phase power](docs/sensors.md#directional-phase-power).

A separate [apparent-power path](docs/sensors.md#apparent-power) discovers VA
entities from valid documented RMS voltage/current pairs on accepted telegrams.
It does not change current topology or reuse previous readings.

DSMR `5` phase current has a second, independent derived path. The first and
subsequent accepted telegrams discover optional derived entities when their
input objects appear, without adding duplicate entities. Individual phase
entities are discovered from object presence even at 0 V; calculation is
unavailable until positive valid voltage and valid directional power arrive,
except for the individual corroborated all-zero convention documented in
[phase current and derived totals](docs/sensors.md#phase-current-and-derived-totals).
Only verified Dutch DSMR 5 AM550-TD2.04 telegrams with four exact zero
registers qualify; missing identity or any invalid input does not qualify.
The exception is isolated from shared P/U arithmetic and aggregate topology.
This does not change the active phases required for totals.
Each accepted telegram then updates these entities using parser objects from
that same telegram; source entities may remain disabled. A complete valid
three-voltage report with explicit zeroes for inactive phases establishes
active topology. Subsequent reports can add phases, but a missing or zero
voltage cannot silently remove a previously active phase. The sensor platform
retains confirmed topology per config entry and shares it with entities
discovered later. A contradictory report invalidates totals for that telegram
without erasing the confirmed phases. Evidence of an additional unconfirmed
phase persists across incomplete reports and reconnects until a complete,
nonconflicting report resolves it; no previous measurement values are reused.
Total discovery requires established,
usable topology and the required objects for every confirmed active phase.
Derived keys are synthetic, so the
update callback publishes both invalidation and recovery on every accepted
telegram and on disconnect. See [current sensor calculations](docs/sensors.md#phase-current-and-derived-totals).

The [current activity phase count](docs/sensors.md#current-activity-phase-count)
reuses the phase diagnostic discovery/update lifecycle. Unlike the native
RMS-only count, a supported positive P/U estimate may establish activity.
All three channels must be classifiable from one accepted snapshot; positive
evidence wins, but unknown is not idle. The new entity never feeds topology,
supervision or overload logic. No extra listener, polling or storage is needed.

Do not create other entities for unsupported or absent OBIS objects. DSMR
variants can differ in the registers they provide, even when the displayed
measurement has the same meaning.

The integration also discovers supported M-Bus devices from the telegram.
Currently recognized device types are gas, heat, and water. Keep their entities
associated with the correct meter/device and channel; do not attach all M-Bus
measurements to the electricity meter.

A complete validated Dutch equipment identifier supplies the local device serial independently of model recognition. The local
`E0054` mapping can populate manufacturer, physical model and decoded equipment
identifier (serial number) on the existing electricity device. Unidentified
meters keep their configured/reported DSMR protocol information in the model
field. When the physical model is known, the same protocol information is
available through a diagnostic sensor on that device. The device identifier
and existing sensor unique IDs remain unchanged; M-Bus identification remains
independent. See [meter code provenance and privacy](docs/sensors.md#electricity-meter-identification).

### Entity metadata

Choose metadata according to the physical meaning and cumulative behavior of the
register, not merely its name.

| Measurement | Typical Home Assistant metadata |
|---|---|
| Instantaneous electricity consumption or delivery | `device_class: power`, `state_class: measurement` |
| Cumulative electricity import or export | `device_class: energy`, `state_class: total_increasing` |
| Cumulative gas consumption | `device_class: gas`, `state_class: total_increasing` |
| Cumulative water consumption | `device_class: water`, `state_class: total_increasing` |
| Cumulative heat energy | `device_class: energy`, `state_class: total_increasing` |
| Active electricity tariff | `device_class: enum` with the declared tariff options |

Use valid Home Assistant units for the selected device class. Where the meter
provides a unit dynamically, preserve that unit or apply an explicit, tested
conversion. Do not label a value with a unit that does not match the underlying
register.

Some phase-level and diagnostic entities are disabled by default. Preserve that
choice unless there is a clear user-facing reason to change it.

### Precision and state validity

Cumulative electricity tariff and total sensors, plus cumulative gas, water,
and heat sensors, set `suggested_display_precision=3`. Home Assistant uses this
metadata for presentation; it does not change the entity's native value. The
integration continues to round native numeric values using `DEFAULT_PRECISION`,
which is also three decimal places.

For `TOTAL_INCREASING` values, preserve valid zero readings and return `None`
for missing, malformed, or non-finite readings. Do not replace missing or
invalid data with zero. Keep unavailable entities, absent OBIS objects, invalid
values, and valid readings distinguishable. For the six raw directional
power entities, an accepted snapshot with an invalid/missing individual
sample is `unknown`, while communication loss or no current telegram is
`unavailable`. Preserve valid zero regardless of voltage. Follow the
[entity-unavailable quality rule](https://contributors.home-assistant.io/core/quality-scale/entity-unavailable/)
and [integration instructions](custom_components/dsmr/AGENTS.md#directional-phase-power);
this does not redefine required-input availability for calculated sensors.

Only the three native current totals use the entry-local resolution
classification described in [phase current](docs/sensors.md#phase-current-and-derived-totals).
Persist only nonidentifying capability markers in DSMR-scoped registry
options, not measurements or the user's sensor settings. On setup, restore
negative evidence from the existing three total records, then reconcile
their marker before first-telegram discovery. Re-establish positive
capability from accepted telegrams; reconnect retains live evidence
within the same setup. On a changed classification, publish the current
telegram and synchronize the marker through the public
[`EntityRegistry.async_update_entity_options`](https://github.com/home-assistant/core/blob/2026.12.2/homeassistant/helpers/entity_registry.py).
Core's [sensor addition and registry-update hooks](https://github.com/home-assistant/core/blob/2026.12.2/homeassistant/components/sensor/entity.py)
calculate the unit-adjusted suggestion. Never call private Core precision
methods or overwrite the user's display precision/units. A matching stale
marker must not prevent a required refresh after reload. Avoid redundant
updates once marker and live classification agree. See the
[development review procedure](docs/development.md#capability-dependent-sensor-metadata-review).
Never change P/U estimates or legacy phase sensor presentation.

For the [three phase voltage diagnostics](docs/sensors.md#phase-voltage-display-precision),
reuse the domain-scoped precision marker helper from the native-total
resolution implementation. Unlike retained capability evidence, voltage
precision reflects the current raw sample. Reconcile existing records to
one at setup and on missing/disconnected data; synchronize each accepted
snapshot before discovery, after updating live entities. New registrations
initialize their own marker. Core handles adjusted suggestions; no changes
to native arithmetic or user-selected options.

## Electricity import, export, and Energy Dashboard

Import and export are separate cumulative quantities. They must remain separate
Home Assistant energy sensors so the Energy Dashboard can distinguish energy
drawn from the grid from energy returned to the grid.

For canonical cumulative totals, apply these rules when implementing or changing
the total sensors:

1. Prefer a native total import/export register when the selected DSMR version
   and telegram provide it.
2. Do not create a second calculated total when the native total is available.
3. When no native total is available, calculate the applicable total from the
   tariff registers defined for that DSMR version. Two-tariff variants use
   tariffs 1 and 2; `5EONHU` uses tariffs 1 through 4 when a native total is
   unavailable.
4. Do not include registers that are not applicable to the selected DSMR version.
5. A calculated total is valid only when every required tariff value is present
   and valid. If a required value is missing or invalid, the calculated total
   must be unavailable rather than treating that value as zero.
6. Expose one canonical import total and one canonical export total per meter.
   Preserve the separate tariff sensors.
7. Do not use a net balance or a combined import-plus-export value as an
   Energy Dashboard import or export source.

Canonical import/export totals prefer their native registers. When the native
register is absent, the integration sums the tariff registers for versions with
a supported fallback. Import and export are handled independently.

| DSMR version | Import/export tariff registers | Native total registers | Canonical total |
|---|---|---|---|
| `2.2`, `4`, `5`, `5B` | Tariffs 1 and 2 | Not defined | Sum tariffs 1 and 2 |
| `5L` | Tariffs 1 and 2 | Defined | Native when present; otherwise sum tariffs 1 and 2 |
| `5S`, `Q3D` | Not defined | Defined | Native register only |
| `5EONHU` | Tariffs 1 through 4 | Defined | Native when present; otherwise sum tariffs 1 through 4 |

The native total takes precedence whenever its OBIS object is present. If that
object is present with an invalid value, the entity is unavailable; it does not
silently switch to tariff data. A tariff fallback is unavailable until all
applicable values are present, numeric, and finite. Zero is a valid reading.
Each config entry exposes at most one canonical import total and one canonical
export total, keeping the existing total entity keys and unique IDs. The
calculated totals use kWh and retain the same electricity device association as
the tariff sensors.

The tariff mapping follows the entity descriptions and supported DSMR versions
in `sensor.py`. Keep this table synchronized with that mapping when changing
register support.

For Energy Dashboard compatibility, verify the device class, state class, unit,
monotonic behavior, reset behavior, and availability of every cumulative energy
entity. Never combine import and export into a single energy source.

## Stable entity and device identity

For non-M-Bus entities, unique IDs are built from the meter/device identifier
and the stable entity-description key:
`{device_serial}_{entity_description.key}`.

Electricity entities use `electricity_meter_id(entry)` to select the saved
serial or the entry ID when the serial is missing or empty. Before forwarding
platforms, setup migrates legacy empty-prefix electricity sensor IDs in place.
It preserves the original device ID when the blank device belongs exclusively
to that meter and the fallback identifier is free. If both devices already
exist, the migration moves this entry's readings to the existing fallback.
Shared devices retain their identifiers and other owners' entities. Only
an exclusively owned, empty, uncustomized duplicate can be removed. Existing
target identities and M-Bus channel keys stay intact.

On a move, an inherited area becomes an entity setting if the target would
change it. A reading disabled through its source device stays disabled on
an enabled target through an entity setting. Explicit entity preferences
and other readings on the target remain unchanged.

M-Bus entities use a distinct format and do not include the entity-description
key:

- When the M-Bus device has a serial identifier, the unique ID is that serial
  identifier alone (`{device_serial}`).
- When it has no serial identifier, the unique ID combines the selected
  `device_serial` and channel (`{device_serial}_{mbus_id}`). The selected
  `device_serial` follows the entity type: gas entities use the configured gas
  meter serial (`CONF_SERIAL_ID_GAS`); water and heat entities retain the
  configured electricity meter serial (`CONF_SERIAL_ID`). If the selected
  value is `None`, the implementation falls back to the config-entry ID
  (`entry.entry_id`).

These identifiers are persisted by Home Assistant. For legacy gas entries without
an equipment serial, a late identifier is migrated at discovery (including after
reload), using the exact owning gas channel's fallback registry entry. The
previous unique ID preserves the binding on later omission; contradictory
identifiers do not publish measurements on that entity. When a matching serial
entity and an unmigrated channel fallback coexist, reuse the serial entity on
identified discovery without overwriting either record. On identifier-less
rediscovery without a recorded binding, retain the existing fallback behavior.
Home Assistant Core 2026.12.2 or newer is required. Device ownership uses
`DeviceEntry.config_entry_id`, entry-scoped device lookup uses
`async_get_device_by_identifier`, and entity migrations use
`RegistryEntry.previous_unique_id`. Device metadata uses `DeviceInfo.as_dict()`.
Core splits formerly shared devices into entry-owned devices; preserve the
registry migrations for installations upgraded from older releases. See
[meter identification](docs/sensors.md#identification-fields-available-to-the-integration).

Treat entity keys and unique-ID construction as compatibility contracts:

- Do not rename an entity key or change its unique-ID format casually.
- If a change is necessary, add an explicit, idempotent entity registry
  migration.
- Preserve existing entity IDs where possible; changing a translation or display
  name must not needlessly change the unique ID.
- Keep electricity, gas, water, and heat devices correctly separated.
- Test migrations against existing registry entries, including already-migrated
  entries and collisions.

The migration logic in `__init__.py` and the M-Bus migration logic in
`sensor.py` must be reviewed together whenever device or entity identity changes.

## DSMR-specific behavior

Do not assume tariff numbering or register availability is identical for every
DSMR version. In particular, tariff translation has version-specific handling
for `5B` and `5EONHU`, and the sensor descriptions restrict several registers
to particular versions.

When adding an OBIS register:

1. Confirm its meaning and unit for each supported DSMR version.
2. Add or update the entity description with the correct version restrictions.
3. Confirm the parser exposes the expected attribute for the relevant telegram.
4. Add or update translations for every supported language.
5. Add tests for presence, absence, invalid values, units, and version-specific
   behavior.

Do not infer register compatibility from another country's DSMR implementation
or from a similar OBIS label alone.

## Translations and naming

Use `translation_key` for user-facing entity names and states. Keep the source
translation structure in `strings.json` aligned with the files in
`translations/`. When adding or renaming a key, update the applicable
translations together.

Do not hard-code translated display names in Python. Entity keys and translation
keys serve different purposes: the entity key is part of the stable entity
identity, while the translation key controls localized presentation.

## Diagnostics and privacy

Diagnostics must help identify parser, connection, and meter issues without
exposing credentials or unnecessary identifying information.

`diagnostics.py` returns the config-entry data and serialized telegram content
after passing both through Home Assistant's `async_redact_data` helper. The
config-entry unique ID is replaced with `**REDACTED**`. The redaction set covers
the configured host and port, the electricity and gas meter serial IDs, and
the parser's standard electricity and M-Bus equipment-identifier fields,
the Q3D equipment serial number, and the EON Hungary COSEM logical device name
and equipment serial number. Home Assistant's helper also applies these key-based
redactions recursively to nested dictionaries and lists.

Review the diagnostics output whenever configuration data or parser telegram
content changes. If a parser version introduces another identifying field, add
its key to `TO_REDACT` and cover it in verification. Never add passwords,
tokens, or other secrets to diagnostic output or logs.

## Tests and verification

For Home Assistant behavior changes, tests should cover the relevant layers:

- Config flow validation, serial/network setup, and protocol fallback.
- Config-entry setup, reload, unload, cancellation, and reconnect behavior.
- Telegram parsing and entity discovery by DSMR version.
- OBIS objects that are missing, malformed, zero, or valid.
- Sensor device classes, state classes, units, precision, and availability.
- Import/export totals, tariff aggregation, and Energy Dashboard semantics.
- M-Bus device discovery, identity, and entity migrations.
- Translation keys and diagnostics redaction.

Inspect the repository's actual test and CI configuration before selecting
commands. Do not assume a test framework or claim that a test has run unless
the corresponding result is available.

## Official Home Assistant references

Use current official developer documentation when implementing or reviewing
Home Assistant behavior:

- [Integration manifest](https://developers.home-assistant.io/docs/creating_integration_manifest/)
- [Config entries](https://developers.home-assistant.io/docs/config_entries_index/)
- [Entity model](https://developers.home-assistant.io/docs/core/entity/)
- [Sensor entities](https://developers.home-assistant.io/docs/core/entity/sensor/)
- [Integration quality scale](https://developers.home-assistant.io/docs/core/integration-quality-scale/)

### Confirmed physical connection options

`physical_connection.py` validates the optional normalized `entry.options["physical_connection"]` mapping (phase-to-rating dictionary and provenance). The Options Flow stages changes until explicit confirmation; clearing removes the mapping. `liander_suggestion.py` reads only public Home Assistant local registry and state APIs; no provider identifiers are persisted. Existing reload listener is reused. The separate `effective_limit.py` resolver combines validated static ratings and current accepted telegram supervision. `EffectiveLimitMonitor` initializes at sensor setup and updates from the reader's accepted snapshots and disconnect transitions; it never alters the existing meter-only supervision entities. The shared `phase_monitoring.py` sampler uses the same effective resolver for confirmed phases, while keeping native RMS inputs separate and preserving meter-only behavior without configuration. One validated physical configuration snapshot is stored in `DsmrState` before platform setup; static/effective diagnostics, topology and monitoring read the same active configuration until reload. The reader updates separate connection-scoped monitoring-channel evidence before dispatching each accepted telegram and clears it on disconnect. Per-phase idle evidence enables monitoring without mutating `observed_phases`; aggregate completeness requires explicit labels without contradictory positive-current evidence or all three observed current-carrying phases. Binary and sensor platforms restore only their own registered monitoring identities and clear live states on invalid inputs or disconnect. Options changes reload the entry.

The Mijn Liander source selector preselects only a unique exact full Dutch electricity meter-number match (plain or ASCII hex). The current entry's telegram and the selected Liander electricity device are the only identity sources. Missing, unsupported or ambiguous numbers leave manual selection available. When the selector opens, the flow captures the DSMR meter identity and eligible Liander sources in memory. At selection and confirmation it checks both meter identities and the Liander config entry and device against that snapshot. A changed identity requires explicit reselection without a default. No source meter number is persisted.

The flow stages edits to the warning thresholds as a validated pair and the update interval separately. At save time it applies those edits to the current entry options. Only an explicit clear or a confirmed replacement changes the physical connection. Manual validation retries keep the submitted rating text and reset confirmation.

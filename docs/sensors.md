# Sensor reference

The DSMR integration creates Home Assistant entities from the OBIS objects
present in received telegrams. The selected DSMR variant can restrict which
registers are supported. Consequently, no installation is guaranteed to expose
every entity described here.

The authoritative entity keys, OBIS references, metadata, and version
restrictions are defined in
[`custom_components/dsmr/sensor.py](../custom_components/dsmr/sensor.py).

## P1 connectivity

The diagnostic binary sensor `p1_meter_connected` is enabled by default on the
electricity meter. It starts OFF and turns ON as soon as the parser accepts a
telegram with at least one populated register. For example, `1-0:1.7.0(00.000*kW)`
counts as a reading. A telegram containing only `1-0:1.7.0()` leaves the state
and deadline unchanged. A valid reading in another register still counts.

The sensor returns OFF on disconnect, connection failure or 120 seconds
without a qualifying telegram, even if the transport stays open. Rejected
frames, blank values and nonfinite numbers cannot extend this deadline.
The sensor remains available while the entry is active.

The timeout is independent of the measurement update interval and reconnect
delay. It allows margin over the typical 1–10 second P1 cadence described in
the [Home Assistant DSMR documentation](https://www.home-assistant.io/integrations/dsmr/).
It is a reception-freshness policy, not a guarantee of any specific meter or
gateway cadence. It does not force reconnection or alter measurement states.
An OFF state cannot identify the cause of the interruption.

## Phase load and pre-warnings

Load is the native measured RMS current divided by its applicable [effective monitoring limit](#effective-monitoring-limits), as a percentage. Without confirmed physical configuration, it remains relative to the active electronic supervision threshold. Available current is the nonnegative difference in amperes. All three available-current sensors suggest zero display decimals in A; their native values and stored HA states retain fractional headroom. Core refreshes the default suggestion when a sensor is added again after reload or restart, without replacing an explicit user display preference. Display rounding is not a conservative estimate of safe additional current; use the unrounded state for calculations. For 26 A on a 25 A phase these read 104% and 0 A. Highest-loaded phase compares unrounded percentages across all installed phases and chooses the first in L1–L3 order on a tie. Missing data makes that comparison unavailable.

Pre-warnings activate at 80% by default and clear strictly below 75%. Each phase has its own latch: one phase entering or leaving its warning band does not alter another phase. With zero hysteresis, activation is inclusive and reset is strictly below the activation percentage. A proven active phase keeps the overall pre-warning on even if another phase is missing; overall off requires complete topology and valid off states for every applicable phase. Configure activation and hysteresis (percentage points) in options. Unknown samples, connection loss, changes to the effective numeric limit, and entry reload reset the affected latch. Changes only to non-limiting contributions or source attribution preserve hysteresis when the effective numeric limit and valid readings remain unchanged. An overall warning reflects any confirmed active phase. Attributes include activation and reset percentages, and phase warnings include current, limit and load. For a delay, use a Home Assistant state trigger with `for:`. Coarse or delayed measurements cannot guarantee safe additional EV or battery load.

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

### Directional phase power

The six per-phase import/export sensors are instantaneous power measurements.
A valid reported power value, including zero, is preserved independently of
phase voltage. With an accepted measurement snapshot, missing or invalid
directional power becomes `unknown`; a disconnect or absence of a current
telegram is `unavailable`. Power updates follow the normal measurement interval.
W and kW readings are interpreted in the entity's registered native power unit.
No missing reading is converted to zero. This follows the Home Assistant
[entity-unavailable quality rule](https://contributors.home-assistant.io/core/quality-scale/entity-unavailable/).

| Current directional power sample | Published state |
| --- | --- |
| Valid zero, regardless of voltage | Numerical zero |
| Valid nonzero, regardless of voltage | Numerical power |
| Missing or invalid in accepted measurement snapshot | `unknown` |
| Disconnect or no current telegram | `unavailable` |
| Register not provided by the supported profile | No invented entity |

This contract concerns the six raw directional power sensors, not the
required-input availability of derived currents or cumulative totals.

Voltage at 0 V is not proof of an absent physical phase. In particular,
Belgian Fluvius 3×230 V meters can use L2 as a measurement reference with a
reported 0 V; some models force individual directional power registers to zero.
See the [Fluvius application note, sections 3.3.1–3.3.2](https://partner.fluvius.be/sites/fluvius/files/2025-12/grid-connections-3-phase-meters-behavior-of-p1values.pdf).
The [released parser maps](https://github.com/ndokter/dsmr_parser/blob/2b8bd5143fb6136c0ad0a2c8efa0ad9dd51ddcc8/dsmr_parser/telegram_specifications.py)
do not expose the grid-configuration register needed to distinguish these
cases reliably. Reported values are not proof of independent physical phase
measurements. The integration does not infer a missing channel from zero voltage.

For display, select only the phases confirmed for your installation in the
dashboard (for example, omit unused L2/L3 cards on a confirmed single-phase
installation). Do not use a zero-voltage rule to hide a physical phase
automatically. Source entities and history are retained. The voltage sensor,
phase topology, cumulative energy and monitoring remain independent.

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

## Number of phases

**Number of phases in use** (`electricity_phase_count`, previously Number of phases) counts strictly positive L1, L2 and L3 voltages in one telegram. Existing entity identity and availability are unchanged. An explicit zero denotes a de-energized phase. Missing or invalid readings, all-zero voltage and disconnection make the count unavailable. An outage can reduce the count even when the installed connection is unchanged. Phase voltage entities can be disabled.

**Number of phases present** (`reported_phase_count`) counts distinct phase channels with at least one valid, explicitly parsed voltage, current or directional active-power register in the accepted telegram. Explicit zeros count; omitted channels do not. A phase with only invalid retained readings makes the result unavailable. No phase evidence, disconnect or an empty telegram is unavailable. The parser can discard malformed lines before delivery; the count describes the accepted parsed snapshot, not discarded raw lines. A reported channel (including a meter-generated zero placeholder) does not prove a physically installed phase or main-fuse rating. Both diagnostics are independent of enabled source entities.

### Current activity phase count

**Phases with current activity** (`current_activity_phase_count`, Dutch
**Fasen met stroomactiviteit**) is an enabled-by-default, unitless diagnostic
integer (0–3). It counts a phase once if the current telegram contains valid
positive measured RMS current or a supported positive P/U estimate. For
example, reported 1/0/0 A and a 0.293 A estimate on L2 yield activity 2
when L3 is independently established inactive; measured-current count stays 1.
P/U estimates active current and do not measure total RMS current.

All three channels must be classifiable. On 5, 5B, 5L and 5S, zero RMS
alone cannot prove inactivity: require a valid zero calculated estimate as
well, or the existing verified DSMR 5 AM550-TD2.04 all-four-zero exception.
Positive RMS remains evidence without P/U. On 4 and 5EONHU only native
current evidence is available to this count, with the meter's resolution
limitations. On 2.2 and Q3D this diagnostic is not discovered. On Belgian
5B ambiguous 3×230 V reports, positive independent RMS evidence is usable,
but P/U and zero placeholders cannot establish inactivity; incomplete
classification yields unavailable. Missing, invalid and disconnected data
never become numerical zero. No phase is omitted based on historic topology
or a zero reading. Exact decoded signs distinguish tiny nonzero readings
even if native floating-point/display precision loses them.

The sensor is discovered when all channels can first be classified, updates
on accepted snapshots and is independent of disabled source entities.
It does not establish installed phases, measure actual total RMS or drive
fuse/overload monitoring. Existing phase diagnostics remain unchanged.

### Telegram capabilities and phase counts

The voltage diagnostic counts positive voltage channels. The current diagnostic counts valid nonzero phase current magnitudes, including export. Three valid measured zeros yield 0. Missing data or a potentially disabled channel yields unavailable. Only demonstrated current on three distinct phases confirms three installed phases. One or two observed currents leave installation membership incomplete. A previously confirmed phase is retained during outages within the config-entry session.

| Variant | Phase voltage | Phase current | Directional phase power | Electronic supervision |
|---|---|---|---|---|
| 2.2 | — | — | — | — |
| 4 | — | L1–L3 | Import/export | — |
| 5 | L1–L3 | L1–L3 | Import/export | — |
| 5B | Wiring dependent | Wiring dependent | Aron or phase based | Shared threshold |
| 5L | L1–L3 | L1–L3 | Import/export | — |
| 5S | L1–L3 | L1–L3 | Import/export | — |
| Q3D | — | — | Variant-specific | — |
| 5EONHU | L1–L3 | L1–L3 | — | Separate phase thresholds |

Based on the dsmr-parser 1.13.0 register maps (identical to 1.12.0). Three positive voltages on a Fluvius 400 V polyphase meter do not prove that three customer phases are wired. A Sagemcom (X)T211 can measure positive L2 current at zero L2 voltage/power. A Landis+Gyr E360 on 3×230 V forces L2 current to zero; the parser does not establish that such a zero is measured. See [Fluvius grid configurations, §§2.3.2 and 3.2–3.5](https://www.fluvius.be/sites/fluvius/files/2025-12/grid-connections-3-phase-meters-behavior-of-p1values.pdf).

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

## Overload warnings

Each applicable phase compares its native measured RMS current against its effective monitoring limit. Without confirmed physical configuration, the electronic threshold remains the sole source. Equality is within the limit. The overall warning activates on any proven exceedance, even with missing readings elsewhere. Incomplete comparisons otherwise produce unavailable. Attributes report currents and limits in A, exceeded phases and the aggregate comparison. The aggregate comparison can be false while a phase warning is on (for example 26, 10 and 10 A with three 25 A limits). An incomplete aggregate is unknown, not false; a known total limit can still be displayed if all applicable limits and topology are known. Disabling the raw RMS sensor entities does not disable internal warning calculations. The meter resolution, telegram interval and configured update throttle can delay or miss overloads. These entities are informational and cannot replace electrical protection.

Example automation trigger (replace the entity ID with yours):

```yaml
triggers:
  - trigger: state
    entity_id: binary_sensor.electricity_meter_current_limit_exceeded
    to: "on"
actions:
  - action: persistent_notification.create
    data:
      message: A measured current exceeds its applicable monitoring limit.
```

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
power-factor readings and use the precision declared by each sensor description,
except for the targeted dynamic voltage default below.

### Phase voltage display precision

The three existing phase voltage diagnostics suggest zero decimals for an
explicit decoded numeric zero in V, and one decimal otherwise (including
a whole nonzero voltage). Each phase is independent: 230.5 → 0 → 231.2 V
changes the default suggestion 1 → 0 → 1 without a reload. Near-zero
nonzero readings retain one decimal even if existing native rounding or
display formatting produces zero. Missing/invalid samples and disconnect
fall back to one decimal, not an invented zero. Native measurement and
availability contracts, default disabling, units and IDs are unchanged.
Home Assistant computes the actual unit-adjusted suggestion using its
registry hooks; explicit user display precision and units take precedence.
The feature applies only where the existing parser exposes voltage
(5, 5B, 5L, 5S, 5EONHU), not 2.2, 4 or Q3D.

The timestamp and text-message entities have different semantics from numeric
diagnostics and must not be treated as ordinary integer-valued diagnostic
measurements.

### Phase current and derived totals

On compatible telegrams containing the phase voltage, current and directional
power registers, the integration can create six optional calculated current
sensors and three optional totals of native phase current. All are disabled by
default and belong to the existing electricity meter. The existing L1/L2/L3
current entity keys, IDs, native values and display precision are unchanged;
A verified Dutch E0054/AM550-TD2.04 or matching Swedish H1 telegram uses the localized RMS phase name. Unknown models use neutral phase names. Qualified scalar totals use Σ RMS to indicate a sum of phase RMS values. Other totals use neutral names.
The three native-current totals are diagnostics. The six P/U sensors always
suggest three display decimals and keep unrounded estimates. For a verified
Dutch DSMR 5 AM550-TD2.04 (E0054), native current uses the whole-ampere
F3(0,0) format ([DSMR 5.0.2 §6.12, p. 21](https://www.netbeheernederland.nl/sites/default/files/2024-02/dsmr_5.0.2_p1_companion_standard.pdf#page=21)).
Only these three native totals may then publish exact integers and suggest
zero decimals. All other profiles or unidentified meters keep three
suggested decimals and the existing unrounded calculation. The parser
decodes current as Decimal, not a capability flag. Fractional values,
a decimal register format (even an integral decimal), out-of-format
magnitudes or contradictory meter evidence conservatively retain three
decimals. The classification is shared per setup entry and saved as a
nonidentifying marker in the existing native-total registry entries. Only
negative evidence is trusted across reload/restart; a newly configured
entry starts fresh. Positive capability must be re-established after reload
and is retained through missing samples and reconnect within that setup.
If no native total has ever been registered, negative evidence cannot yet
be persisted across reload.

For the three native totals, the default suggestion follows these
transitions (in the native ampere unit):

| Accepted data or setup event | Capability | Suggested decimals |
| --- | --- | --- |
| First complete telegram without verified identity | Unknown | 3 |
| Verified whole-ampere meter and no contrary evidence | Whole | 0 |
| Missing identification or reconnect in the same setup | Retain evidence | Unchanged |
| Reload after whole-ampere classification, followed by unidentified complete data | Unknown | 3 |
| Re-identification after that reload | Whole | 0 |
| Fractional or contradictory evidence | Decimal required | 3 |
| Reload with saved decimal-required evidence | Decimal required | 3 |

Setup reconciles the saved capability marker before discovery, so a later
verified telegram refreshes Core's stored precision suggestion even if the
previous setup used whole amperes. While no valid measurement is available,
the sensor remains unavailable. User-selected display precision and units
remain under HA control and can change the displayed result; the table
describes the integration's default in A, not a forced frontend setting.
No rounding of the underlying current calculation is introduced.

The phase calculation converts each directional power reading from kW to W
(or accepts W), checks both directions, and uses
`abs(import_W - export_W) / voltage_V`. Import and export calculated totals add
their corresponding per-phase `power_W / voltage_V` contributions. Opposite
directions on different phases are added as magnitudes, without cancellation.
The native combined total adds the reported phase currents in A. The native
directional totals allocate each reported magnitude to import or export based
on the *same phase's* power registers; the current registers themselves do not
report a direction. When both powers are zero but the native current is not,
or both are positive, both directional native totals are unavailable.

A complete set of three valid voltage registers confirms which phases are
energized: positive V means connected, explicit `0 V` means inactive. Missing
or invalid voltage is not treated as an inactive phase. Once a phase has been
confirmed active, it remains required through subsequent telegrams; a
temporary loss of voltage or a missing phase reading cannot silently reduce
the total. A new complete report can add a newly energized phase. A
contradictory 0 V phase or evidence of an unconfirmed active phase in an
incomplete report invalidates totals without erasing confirmed topology.
Evidence of an unconfirmed phase persists through subsequent incomplete
reports and reconnects until a complete, nonconflicting voltage report
resolves it. Only topology evidence is retained, never earlier measurements.
Confirmed topology belongs to the meter, not to an individual sensor.
Later accepted telegrams discover phase sensors and totals when the required
objects first appear, without duplicating existing sensors. Totals are
discovered only after topology is confirmed and the required objects are
present for every confirmed phase. Individual calculated phase sensors are
discovered whenever their voltage and both power objects exist, including
at 0 V. They normally remain unavailable until valid positive voltage and valid
directional power values are received. For Dutch DSMR 5 meters identified
from the current telegram as Iskraemeco AM550-TD2.04 (E0054), a narrow
exception returns 0 A on an individual phase only when its voltage,
meter-reported current, import power and export power are all explicitly
valid exact zero in that same telegram. This is a corroborated reported
zero-state convention, not division by zero, an RMS fallback or proof of
physical absence. Meter quantization can hide small currents. Missing
identity, missing or invalid readings, nonzero inputs, and unverified meter
or regional channel semantics retain the existing unavailable behavior.
No aggregate current calculation uses this exception. The register
definitions are in [DSMR 5.0.2 §7.1, p. 26](https://www.netbeheernederland.nl/sites/default/files/2024-02/dsmr_5.0.2_p1_companion_standard.pdf);
the existing verified meter mapping and AM550-T connection documentation
are described below. Fluvius 5B restrictions remain unchanged. The same
entity recovers when its voltage returns, without duplicate discovery. Discovery does not imply
that the phase is electrically active or should be included in a total.
Totals need every required phase input in the *same* accepted telegram.
Native current magnitudes are calculated independently of voltage, and
positive-voltage P/U estimates independently of reported current magnitudes. However, the
shared topology validation can invalidate totals of either kind if a
0 V phase reports contradictory current or power.
Invalid inputs, unsupported units, conflicts, nonfinite results and disconnects
make the affected measurements unavailable until valid data returns.

The [AM550 user manual](https://pdfcoffee.com/am550-um-v300-eng-pdf-free.html)
describes the AM550 phase-current measurement as instantaneous RMS. The
[Iskraemeco product sheet](https://iskraemeco.com/wp-content/uploads/2023/06/Smart-energy-product-portfolio_june23.pdf)
also notes that an AM550-T can have fewer than three phases connected. The
[Dutch P1 companion standard](https://www.netbeheernederland.nl/sites/default/files/2024-02/dsmr_5.0.2_p1_companion_standard.pdf)
labels the native registers instantaneous current but does not mandate the
measurement algorithm for every supported meter. Thus `(RMS)` follows the
verified AM550-E/T measurement semantics in manual §§7.2, 7.5.4 and 8.3.1.2. A protocol version alone supplies no model evidence. Belgian wiring and disabled channels prevent generic per-phase P/U or total calculations without a verified profile.
Reported current can have only whole-ampere resolution. A calculated current
uses active power and assumes unity power factor; it is **not** a measurement
of RMS current. Scalar totals are not neutral current, a single conductor's
current, a fuse rating or suitable for safety-critical overload monitoring.

## Apparent power

The L1/L2/L3 and total apparent-power entities use the same accepted telegram:
`S = U_rms × I_rms` in VA. The total is the arithmetic sum of the three
independently validated channels, not a vector total or a neutral current.
For example, 230 V × 2 A = 460 VA even if active power is only 250 W.
No P/U-derived current, manual voltage, active-power sign or inferred power
factor enters the calculation. The native value is unrounded, with a default
two-decimal display suggestion. Whole-ampere quantization may hide small loads;
a zero reported current is not proof of no load. VA is not energy or protection.

| Integration parser profile (1.13.0) | VA support and evidence |
| --- | --- |
| 2.2, Q3D | No native phase voltage/current pair in the released map. |
| 4 | Native phase current, no phase voltage in the supported map (4+ is not an integration option). |
| 5 | Recognized E0054/AM550-TD2.04 only; [AM550 manual §7.2](https://pdfcoffee.com/am550-um-v300-eng-pdf-free.html) documents phase RMS current and voltage. Other models require evidence. |
| 5S | Matching Swedish H1 telegram; [Swedish industry recommendation v2, Annex 3 pp.22–23](https://www.vbenergi.se/globalassets/webben/elnat/smarta-elmatare/branschrekommendation-lokalt-granssnitt-v2_0-201912.pdf) defines both phase RMS registers. |
| 5B | [eMUCS P1](https://partner.fluvius.be/sites/fluvius/files/2025-09/digital-metering-system-emucs-p1-v2-1.pdf) exposes current/voltage; the [Fluvius wiring note](https://partner.fluvius.be/sites/fluvius/files/2025-12/grid-connections-3-phase-meters-behavior-of-p1values.pdf) documents ambiguous 3×230 V Aron wiring, so independent RMS pairs cannot be assumed. |
| 5L, 5EONHU | [Luxmetering P1](https://www.luxmetering.lu/pdf/SPEC%20-%20E-Meter_P1_specification_20210308.pdf) and [E.ON P1](https://www.eon.hu/content/dam/eon/eon-hungary/documents/Lakossagi/aram/muszaki-ugyek/P1_por_felhasznaloi_interface_felhasznaloi_tajekoztato_2023_10_03.pdf) list current/voltage, but independent RMS semantics are not yet established. |

No supported map includes a native instantaneous apparent-power register;
MSn and 5ESOLT have directional apparent-power mappings but are outside the
integration's supported profiles. See [released parser maps](https://github.com/ndokter/dsmr_parser/blob/v1.13.0/dsmr_parser/telegram_specifications.py).
In a supported profile, each sensor is discovered on its first valid value.
Idle positive-voltage phases can report 0 VA. At 0 V only a verified AM550
all-four-zero phase (voltage, current and both active-power directions) can
contribute 0 VA. Total discovery and updates require all three channel results,
including explicit verified zeroes for a one-phase/nonconsecutive connection;
an omitted phase never becomes zero. This does not prove installed topology.
Missing/invalid source data, ambiguous profile or disconnect make affected
discovered sensors unavailable. Recovery uses only fresh telegrams; raw source
entities need not be enabled. Meter/wiring breadth and physical accuracy
remain subject to hardware acceptance.

## Maximum current (total)

Two distinct diagnostics cover [issue #27](https://github.com/HiDiHo01/dsmr/issues/27):

- `main_fuse_rating_total` sums every explicitly confirmed installed phase rating using the existing #47 configuration. It is available without a telegram, independent of temporary voltage loss or source-entity enablement, and becomes unavailable when configuration is cleared or invalid. Its icon is `mdi:fuse` and attributes are `installed_phase_count`, `phase_ratings` (phase-to-amperage mapping) and `source` (manual or confirmed Mijn Liander). The native value is never rounded; whole amperes have suggested display precision zero.
- `supervision_current_total` is the existing live electronic diagnostic, discovered only after all three phases have carried valid positive RMS current in the current config-entry generation and all three applicable electronic thresholds are valid. A Belgian 25 A shared threshold gives 75 A in that case; Hungarian independent thresholds are summed separately. Missing or deactivated supervision and disconnect make the live aggregate unavailable. A reload requires renewed evidence. Configured physical ratings do not substitute for the live registers or for this legacy evidence requirement. See [eMUCS P1 §3.2, note 3](https://partner.fluvius.be/sites/fluvius/files/2025-09/smart-metering-system-emucs-p1-v1-7.pdf).

| Confirmed physical connection | Total main fuse ratings |
| --- | ---: |
| 1 × 25 A / 1 × 35 A | 25 A / 35 A |
| 3 × 25 A / 3 × 35 A | 75 A / 105 A |
| 3 × 40 A / 3 × 63 A / 3 × 80 A | 120 A / 189 A / 240 A |
| L1 25 A, L2 35 A, L3 40 A | 100 A |
| Unknown or invalid configuration | Unavailable (not discovered if never configured) |

Neither sum is a single fuse rating, neutral current, RMS measurement or permission to exceed an individual phase limit. No automatic physical rating can be obtained from the supported P1 mappings (#26). The existing stable keys replace the originally proposed duplicate `max_current_total` key; no extra sensor or automatic fallback is needed.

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

## Maximum current per phase

The Belgian register describes electronic supervision shared across phases. Its deactivated value depends on the reported eMUCS interface version (see below). Hungarian registers contain per-phase thresholds. The source attribute is `meter_supervision`. Missing or unsupported readings and disconnects produce unavailable. These settings do not establish physical fuse capacity. Optional manually confirmed physical ratings are separate configuration and do not alter these electronic supervision entities. Parser 1.13.0 exposes the Belgian shared and Hungarian individual supervision registers as `FUSE_THRESHOLD_L1` and `FUSE_THRESHOLD_L1/L2/L3`, respectively. None of the eight supported profiles exposes a verified direct physical-fuse rating in this parser release. Existing diagnostic entities retain their unique IDs, translation keys and disabled-by-default settings; enable them in the entity registry if needed. Unequal Hungarian limits are kept separate. The diagnostic is informational, not certified protection, and does not change the actual connection limit.

#### Source and discovery contract (parser 1.13.0)

| DSMR profile | Meter-reported electronic supervision | Physical fuse rating from P1 |
| --- | --- | --- |
| 2.2, 4, 5 | No supported register | Not verified |
| 5B | `1-0:31.4.0` (shared threshold) | Not verified |
| 5L, 5S, Q3D | No supported register | Not verified |
| 5EONHU | `1-0:31.4.0`, `1-0:51.4.0`, `1-0:71.4.0` (independent thresholds) | Not verified |

The [Dutch DSMR 5.0.2 standard, section 6.12, pp. 19–23](https://www.netbeheernederland.nl/sites/default/files/2024-02/dsmr_5.0.2_p1_companion_standard.pdf) does not publish a standardized physical connection fuse rating in its P1 register table. [Belgian eMUCS P1 v1.7.1, pp. 10–11](https://partner.fluvius.be/sites/fluvius/files/2025-09/smart-metering-system-emucs-p1-v1-7.pdf) documents a shared electronic setting for polyphase meters and the deactivated sentinel. The [E.ON Hungary P1 user guide, p. 5](https://www.eon.hu/content/dam/eon/eon-hungary/documents/Lakossagi/aram/muszaki-ugyek/P1_por_felhasznaloi_interface_felhasznaloi_tajekoztato_2023_10_03.pdf#page=5) identifies these three registers as current-limitation thresholds; L2 and L3 apply only to three-phase meters. The [released parser map](https://github.com/ndokter/dsmr_parser/blob/v1.13.0/dsmr_parser/telegram_specifications.py) supports the three independent registers. Neither source identifies them as the physical connection fuse capacity. The guide covers E.ON meter settings and does not guarantee identical register availability for other Hungarian operators. No direct physical-rating field has been verified for any supported profile in this investigation. Automatic acquisition is unsupported for the current profile set and parser 1.13.0, as agreed in [issue #26](https://github.com/HiDiHo01/dsmr/issues/26). This conclusion concerns the released mappings, not every possible proprietary meter or firmware. Reconsider only when a documented applicable physical-rating register and released parser support are available.

The existing diagnostic entities are discovered only when their supported register is present. Present invalid values remain unavailable; an absent register does not discover a sensor. The Belgian positive threshold range depends on the version information in OBIS `0-0:96.1.4` (parser `BELGIUM_VERSION_INFORMATION`). For eMUCS 1.7.1 the legacy upper bound is 998 A and 999 A is deactivated. The [eMUCS-P1 2.1.1 specification, tables 8 and 9, pp. 28 and 32](https://partner.fluvius.be/sites/fluvius/files/2025-09/digital-metering-system-emucs-p1-v2-1.pdf) documents version code `50221`, an upper bound of 999.98 A and 999.99 A as deactivated. Only this verified code enables the extended range; missing, malformed or other unverified version codes retain the conservative legacy bound. Zero remains unavailable by the integration's positive-limit contract. No native rounding, no version inference from value formatting, no reuse of prior version information, and no application of Belgian sentinel rules to Hungary. Native fractions are retained, and whole-ampere presentation is suggested only for whole-ampere values. Existing registry preferences and historical metadata are preserved.

A physical connection rating requires documented connection data; do not infer it from measured current, phase count, meter hardware rating or the electronic threshold. Use the separate [physical connection configuration](#physical-connection-configuration) implemented under [issue #47](https://github.com/HiDiHo01/dsmr/issues/47), with explicit manual confirmation or an explicitly confirmed Mijn Liander suggestion. For example, a confirmed 35 A main fuse and a live 25 A electronic threshold remain two separate diagnostics. If the threshold is missing, invalid, deactivated or the meter disconnects, the electronic diagnostic is unavailable even while the static 35 A rating remains available. No physical rating or effective monitoring limit substitutes for the electronic diagnostic.

## Device identity

When the saved electricity serial is missing or empty, the P1 diagnostic,
protocol sensors, measurements and limits share the config-entry ID as
their meter identifier. This keeps them on the same electricity device.

Electricity and M-Bus devices have distinct device associations. M-Bus entity
identity and migration rules are compatibility-sensitive; see the
[Home Assistant integration guide](../home-assistant.md#stable-entity-and-device-identity)
before changing entity keys, unique IDs, or device identifiers.

### Electricity meter identification

The offline mapping currently recognizes exactly one Dutch electricity meter
type. The complete `EQUIPMENT_IDENTIFIER.value` must be 34 hexadecimal characters
encoding 17 ASCII characters: `E`, four type-code digits, ten numeric serial
characters and two year digits. Only the Dutch `2.2`, `4` and `5` configuration
variants are eligible. Unknown codes, other national formats and malformed
values leave the model's existing DSMR protocol fallback in place.

| Dutch type code | Manufacturer shown | Model shown | Provenance |
| --- | --- | --- | --- |
| `E0054` | Iskraemeco | AM550-TD2.04 | [Windesheim meter catalogue](https://github.com/energietransitie/dsmr-info/blob/main/dsmr-e-meters.csv) and [survey](https://github.com/energietransitie/twomes-windesheim-assendorp2021-dataset/blob/main/data_management/recruitment/QualtricsSurvey_Twomes_v10.qsf); [manufacturer's Netherlands overview](https://iskraemeco.com/company/success-stories/fair-and-dual-fuel-solution-for-the-netherlands/) confirms the full manufacturer name. |

The [Dutch meter requirements](https://www.netbeheernederland.nl/sites/default/files/2024-02/dsmr_v4.2.3_final_main.pdf)
define the equipment identifier's parts. The code-to-model association above
comes from research data rather than an operator's or manufacturer's definitive
type-code registry. Additional types need independent verification before they
are included.

For a verified meter, Home Assistant displays the **complete decoded equipment
identifier** in the device's serial-number field; it is not truncated to `E0054`.
That identifier can be used to identify an installation, so keep device-info
screenshots and raw telegrams private. Diagnostics redact the identifier, and
no lookup or identifier transmission takes place at runtime. A conflicting
previously registered identification is retained instead of guessing a model.
Protocol metadata is exposed by two diagnostic sensors on the same electricity
device; it is never labelled as firmware or hardware. M-Bus devices do not use
this electricity meter mapping.

### Protocol version diagnostics

- `dsmr_version` (DSMR protocol version) reports only a recognized
  `P1_MESSAGE_HEADER` value from the current accepted telegram, not the
  configured parser profile. Supported codes are `22` → `2.2`, `40` → `4.0`,
  `42` → `4.2` and `50` → `5.0`. Missing, malformed or unverified regional
  codes are unavailable, including during connection loss. In parser 1.13.0,
  profiles 4, 5, 5L and 5S expose this register; 2.2, 5B, Q3D and 5EONHU do not.
  No version is inferred from a Belgian regional-version register.
- `dsmr_configured` (DSMR configured) exposes the exact saved profile:
  `2.2`, `4`, `5`, `5B`, `5L`, `5S`, `Q3D` or `5EONHU`.
  It remains available before the first telegram and during disconnection.

Both are diagnostic string sensors with stable meter-specific identifiers.
Existing automations comparing the old combined `dsmr_version` state must
switch to the plain reported version or use `dsmr_configured` for the
configured profile. No parser reconfiguration occurs on a mismatch.
Device model metadata and physical meter identification remain unchanged.

Diagnostics must redact configured meter identifiers and equipment identifiers.
Do not include real meter identifiers or complete unredacted telegrams in
documentation, test fixtures, examples, or issue reports.

The parser maps 5S to the Swedish ASCII profile. The integration checks its timestamp and reactive energy objects before using the Swedish profile label. See the [Swedish grid operator’s interface description](https://www.eem.se/privat/elnat/elmatare/han-porten/fragor-och-svar-om-han-porten). On Belgian 3×230 V, a positive L2 current remains valid independently of the L2 voltage. The scalar magnitude total requires three usable measurements. Directional and P/U estimates require positive phase voltage evidence on all three Belgian channels.

DSMR 4 has no phase-voltage register in the supported parser map. Native totals require observed positive current on all three channels in one accepted telegram. Once established in the entry session, a later measured zero remains valid; a missing measurement makes the total unavailable.

### Identification fields available to the integration

For Dutch DSMR 2.2, 4 and 5, the complete validated ASCII equipment number can populate the electricity device serial even when the type code is unknown. The existing protocol-model fallback and verified registry metadata are preserved. The E0054 mapping remains the only physical model mapping.

The supported gas, heat and water registers do not provide a verified
manufacturer or model. Medium, channel and equipment numbers alone cannot
identify an M-Bus model. See [issue #15](https://github.com/HiDiHo01/dsmr/issues/15).

Missing or empty M-Bus equipment identifiers must not prevent discovery of
otherwise valid readings. A legacy gas config entry without a saved gas serial
uses the existing config-entry/channel fallback. Only a nonblank string can
trigger the existing M-Bus identifier migration; valid identifiers retain their
original representation. On discovery after a reload, a late gas identifier
migrates only the exact same entry's gas channel fallback. The entity ID,
registry identity and user settings are preserved; an exclusive fallback device
keeps its device ID. Shared fallback devices are not removed. The registry's
previous unique ID records the channel binding, allowing later reloads without
the identifier to reuse the migrated entity. A contradictory identifier or
medium makes that entity unavailable rather than mixing readings. An occupied
target is not overwritten. If a valid reported identifier matches an already
registered gas entity on the same entry and device, with no contradictory
recorded channel binding, reuse that entity even if the fallback also exists.
Keep both registry records and their history; do not activate the fallback for
that identified telegram. Without an identifier at a later discovery boundary,
the separate fallback remains the safe choice unless a prior migration recorded
the binding. No inferred merge or automatic deletion of duplicate records. Registries without previous-unique-ID support retain
the fallback instead of risking duplicate history. No new manufacturer/model
inference or changes to water/heat fallback identities are introduced.

The structured P1 identification interface from
[dsmr-parser #208](https://github.com/ndokter/dsmr_parser/pull/208) is available
in parser 1.13.0 as `Telegram.p1_identification`. It is `None` for missing or
unsupported headers. The optional structure exposes `manufacturer_code`,
`baud_rate_code`, the opaque `identification` suffix and `raw_header`.
`P1_MESSAGE_HEADER` remains the protocol-version register; the slash-prefixed
identification line is a separate concept. The new property is omitted from
register iteration, dictionary access, string representation and `to_json()`.

The integration uses only `manufacturer_code` from this structure.
The documented [ISK code](development.md#structured-p1-manufacturer-identification-issue-77)
can fill a missing electricity device manufacturer with **Iskraemeco**, even
without a serial. Unknown or missing codes supply no manufacturer. The raw
header and opaque suffix stay private. They do not establish a model, serial,
firmware, connection capacity or M-Bus identity.

A later version register can update the protocol model. If the reader first
observed a provisional Dutch serial and then recognizes an E0054 meter, it
can upgrade that same device to the recognized serial and **AM550-TD2.04**.
The stored serial must still match the provisional one. An unrelated
manufacturer, a conflicting physical model or a different serial blocks
replacement. Existing entity and device identifiers stay unchanged.

## Physical connection configuration

The optional DSMR Options Flow stores confirmed installed phase labels and positive, finite fuse ratings independently of the meter telegram. Choose Keep, Configure manually, Clear or (when eligible local source states exist) Import from Mijn Liander. Manual values must come from connection documentation or the grid operator. Do not inspect sealed electrical equipment. A common rating applies to every explicitly selected phase; individual ratings can differ. Nothing is prefilled from an assumed standard rating. Existing general options are preserved; cancelling the flow does not save partial changes.

Mijn Liander suggestions use the local registered electricity capacity sensor and, where available, same-device phase count. Select the correct source entity explicitly, verify the connection independently (including multi-address accounts), confirm the phase labels and accept the snapshot. The displayed update time is the Home Assistant state timestamp, not proof of a fresh provider reading. Missing/conflicting/malformed source data is not accepted. A changed proposal requires renewed confirmation. A unique exact full Dutch electricity meter-number match (plain or ASCII hex) can preselect the source when the current DSMR entry has a compatible identifier. Missing or ambiguous matches require manual source selection; a changed meter identity requires reselection. No external API calls, hard dependency or polling. Saved normalized ratings and provenance remain static; clear or reimport explicitly. No source identifiers or raw account data are stored.

If a rating fails validation or you forget to confirm, the form keeps your entered values for correction. Check the values and confirm again. If Mijn Liander becomes unavailable, your pending general settings remain on the options form until you save or cancel. Declining a suggestion keeps the latest saved connection, including a change or removal in another session.

### Static physical connection diagnostics

| Entity key | Meaning |
| --- | --- |
| `configured_phase_count` | Number of explicitly confirmed phase labels |
| `main_fuse_rating_l1/l2/l3` | Configured physical fuse rating (A) for each selected phase |
| `main_fuse_configuration` | Explicit phase labels and ratings, for example `L1 25 A, L2 35 A, L3 40 A` |
| `main_fuse_rating_total` | Sum of all configured phase ratings (A), not a single fuse rating or neutral current |

These diagnostic entities are enabled by default, associated with the electricity meter, and have no measurement state class. The native numeric values are not rounded; whole amperes have suggested display precision zero. The `source` attribute distinguishes `user_configured` from `mijn_liander_confirmed`; neither represents independently verified hardware. Static values are independent of telegram availability, load, voltage and supported protocol. New entities are created only for configured values. Clearing configuration or removing a phase retains previously registered entities and makes their inapplicable values unavailable. Reconfiguring restores the same registry identities.

### Effective monitoring limits

The diagnostic sensors `effective_current_limit_l1/l2/l3` expose the smaller of the applicable physical rating and the active electronic supervision threshold, in A without rounding. A single valid source is sufficient; neither means unavailable. They have no measurement state class and do not measure actual current.

For example, a confirmed 35 A main fuse with a 25 A electronic setting yields 25 A; if the meter disconnects or omits/deactivates its threshold, the result falls back to 35 A. Electronic-only values become unavailable. Every accepted telegram replaces the previous electronic contribution (subject to the configured update interval); disconnect/reconnect transitions bypass that interval. Explicitly configured phase labels determine applicability when present. Without configuration, a Belgian shared threshold applies to phases with existing positive-current evidence or a valid idle current and positive voltage; Hungarian independent registers provide phase-specific electronic settings without asserting physical topology. Other profiles have no verified electronic threshold.

Attributes: `source` identifies the participating source(s), `limiting_source` identifies the smaller source (both on exact equality), `physical_rating` and `electronic_threshold` contain the individual values or null, and `physical_source` preserves manual or user-confirmed Liander provenance. Source values are `user_configured`, `mijn_liander_confirmed`, `meter_supervision`, and `both`. Clearing or reducing configuration retains registered entity IDs; availability is recalculated from applicable sources. No rating is inferred from measured current or voltage.

#### Optional Mijn Liander suggestions

Use the existing DSMR Options Flow to import an eligible local Mijn Liander capacity suggestion. Confirm the correct installation, phase labels and rating before saving. Effective limits then use the saved `mijn_liander_confirmed` physical snapshot exactly like a manually configured rating, retaining its provenance even when Mijn Liander is absent or unavailable. Changes to provider states do not update a confirmed rating automatically; reimport and confirm explicitly to change it. Clearing removes the physical contribution. No second provider integration, API request, dependency or polling is added by the effective limit resolver.

Existing meter-only supervision and total supervision sensors are unchanged. The overload and pre-warning binary sensors, phase load, available current and highest-loaded phase now use the same effective resolver for confirmed phases, including a confirmed Mijn Liander rating. Their existing unique IDs and registry preferences are retained.

**Discovery and completeness.** Explicitly configured phase labels determine the applicable set. Without confirmed labels, a valid idle RMS reading is sufficient for a Belgian phase with positive voltage or a Hungarian phase with an applicable individual threshold; the Belgian ambiguous zero L2 channel remains excluded when voltage is absent/zero. This is channel evidence, not proof of installation topology. The separate monitoring-channel evidence is retained across partial telegrams during the same connection and cleared on disconnect. A fresh valid idle L1/L3 current and threshold remain usable when voltage is omitted after discovery. Belgian zero L2 still requires positive voltage in the current telegram; neither current nor threshold is cached. Without confirmed labels, aggregate OFF and highest-loaded phase require positive-current evidence for all three phases over the current entry lifecycle. With confirmed labels, complete valid readings for exactly those phases suffice, including single-phase and nonconsecutive connections. Positive-current evidence on an explicitly excluded phase contradicts the saved topology: aggregate OFF and highest-loaded phase remain unavailable; individual configured phases still report valid comparisons. Review the saved labels before relying on aggregate monitoring. Missing readings do not suppress a proven overload on another phase. Profiles without native phase-current registers (2.2, Q3D) can show configured limits but cannot provide live warnings/load/headroom; these states are unavailable. A missing register is never a measured zero.

**Provenance.** Per-phase monitoring attributes contain `current`, `current_limit`, `limit_source`, `limiting_source`, `physical_source`, `physical_rating` and `electronic_threshold`. Aggregate monitoring exposes per-phase source, limiting-source and physical-source maps; its total current and total limit (where applicable) sum only the complete confirmed/evidenced phase set. They are not neutral current or a single fuse rating. During disconnect, live states become unavailable even when a configured limit remains known. Cleared or removed phases retain previously registered identities and unavailable states unless a valid meter-only contribution becomes applicable.

Neither static nor effective limits or warnings are certified electrical protection.

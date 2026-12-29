# DSMR Smart Meter for Home Assistant

A Home Assistant custom integration for reading Dutch Smart Meter Requirements (DSMR) telegrams from a smart meter's P1 interface.

The integration receives meter data over a directly connected serial interface or a TCP connection and publishes the measurements as Home Assistant sensor entities. It supports electricity meters and compatible M-Bus meters such as gas, water, and heat meters.

Physical connection ratings require verified fuse data. See [electronic supervision totals](docs/sensors.md#maximum-current-total).

## Features

- **Serial and network connections** — connect to a local serial/USB P1 interface or to a P1 reader that exposes a TCP endpoint.
- **Multiple DSMR variants** — select the parser profile during setup; separate [protocol diagnostics](docs/sensors.md#protocol-version-diagnostics) distinguish the configured profile from the meter-reported version.
- **Electricity monitoring** — instantaneous import and export power, tariff registers, and cumulative import/export totals when the meter provides the relevant data.
- **Automatic cumulative totals** — where native total registers are not available, supported DSMR variants get totals calculated from their applicable tariff registers.
- **M-Bus meters** — discover supported gas, water, and heat meter channels when they are present in the telegram.
- **Electricity meter identification** — show a verified Dutch meter's manufacturer and model from a locally documented meter-type code.
- **P1 connectivity** — the [diagnostic binary sensor](docs/sensors.md#p1-connectivity) tracks telegrams with at least one populated register, including zero power, independently of the measurement update interval.
- **Diagnostic measurements** — optional phase, voltage, current, power-quality, and meter diagnostic sensors where supported by the meter.
- **Home Assistant Energy Dashboard** — separate cumulative electricity import and export sensors with energy metadata.
- **Configurable update interval** — control the minimum interval between entity updates.
- **Diagnostics with redaction** — download integration diagnostics without exposing configured connection details or known meter identifiers.

The sensors created for a particular installation depend on the DSMR version and on the OBIS objects actually present in the received telegram. The integration does not create entities for measurements that the meter does not provide.

Independent effective-limit warnings can [trigger Home Assistant automations](docs/sensors.md#overload-warnings).

## Requirements

- Home Assistant Core **2026.12.2 or newer**. Earlier versions are unsupported.
- A smart meter with an accessible P1 interface.
- A compatible serial P1 adapter or a network P1 reader exposing a TCP connection.
- The DSMR version used by the meter.

The integration requires [`dsmr-parser>=1.13.0`](https://pypi.org/project/dsmr-parser/1.13.0/) to decode telegrams. Home Assistant installs the dependency from the manifest. The test suite pins 1.13.0. This release adds optional structured P1 identification; existing sensor and device identities remain unchanged. See [device identity](docs/sensors.md#device-identity) for details.

At 20 A on a 25 A phase the default [pre-warning](docs/sensors.md#phase-load-and-pre-warnings) activates at 80% with 5 A theoretical headroom. Available current per phase defaults to whole-ampere presentation without rounding the underlying value; user display preferences are retained.

## Installation

### HACS

1. Open **HACS** in Home Assistant.
2. Open the integrations section.
3. Open the HACS menu and select **Custom repositories**.
4. Add this repository:
   `https://github.com/HiDiHo01/dsmr`
5. Select **Integration** as the category and add the repository.
6. Find **DSMR Smart Meter** and install it.
7. Restart Home Assistant.

If the repository is already available in your HACS integration list, install it directly without adding it as a custom repository.

### Manual installation

1. Download or clone this repository.
2. Copy the `custom_components/dsmr` directory into your Home Assistant configuration directory so that the resulting path is:

   ```text
   <config>/custom_components/dsmr/
   ```

3. Check that the directory contains `manifest.json`, `sensor.py`, and the other integration files.
4. Restart Home Assistant.

## Configuration

After installation:

1. Go to **Settings → Devices & services**.
2. Select **Add integration**.
3. Search for **DSMR Smart Meter**.
4. Select the connection type and follow the configuration flow.

### Serial connection

Choose **Serial** when the P1 adapter is connected directly to the Home Assistant host.

- Select the detected serial device from the list.
- If the device is not listed, choose **Enter Manually** and enter its device path.
- Select the DSMR version used by the meter.

The operating-system device path depends on the host and adapter. Common Linux paths include `/dev/ttyUSB0` and stable paths under `/dev/serial/by-id/`. Use the actual path exposed by your Home Assistant host.

The Home Assistant process must have permission to access the serial device. Ensure that no other application is exclusively using the P1 adapter.

### Network connection

Choose **Network** when the P1 reader is reachable over your local network.

Enter:

| Setting | Description |
| --- | --- |
| Host | IP address or hostname of the P1 reader |
| Port | TCP port exposed by the P1 reader |
| DSMR version | Protocol version used by the smart meter |

Use the host and port configured on your P1 reader. The integration does not assume that every network P1 reader uses the same TCP port.

### Supported DSMR version selections

Select the version that matches the meter or the documentation supplied by your meter operator or P1 interface:

- `2.2`
- `4`
- `5`
- `5B` — Belgian DSMR variant
- `5L` — Luxembourg DSMR variant
- `5S` — Swedish variant
- `Q3D`
- `5EONHU` — E.ON Hungary variant

These are parser/configuration variants, not a guarantee that every meter using that label exposes every possible register. Entity discovery is based on the received telegram.

During setup, the integration attempts to establish communication and validate a telegram. It first tries the standard DSMR protocol and can fall back to the RFXtrx protocol. For the `5S` variant, the usual equipment identifier is not required; verify that telegrams are actually arriving if entities do not appear after setup.

## Sensors and devices

The integration creates entities from the OBIS objects available in the telegram. Depending on the meter and selected DSMR variant, entities can include the following.

### Electricity meter identification

When a complete Dutch electricity equipment identifier contains the supported
meter code `E0054`, the electricity device shows **Iskraemeco** as manufacturer,
**AM550-TD2.04** as model and the complete decoded meter number as its serial
number. Other valid Dutch codes supply only a serial. Invalid formats supply
no serial.

A supported P1 header with manufacturer code `ISK` can also identify
**Iskraemeco** when the equipment number is missing or its type is unknown.
The device keeps the DSMR protocol information as its model until the meter
type is recognized. The **DSMR protocol version** diagnostic sensor continues
to report the protocol independently of the physical model. The integration
does not infer firmware or hardware versions from the header.

The decoded equipment identifier is private: it contains the serial portion of
the meter number. Do not share screenshots of device details or unredacted
telegrams. The integration performs no online lookup and does not send the
identifier to a third party. See [supported code and sources](docs/sensors.md#electricity-meter-identification).

### Electricity meter

| Measurement | Description |
| --- | --- |
| Current electricity usage | Instantaneous power drawn from the grid |
| Current electricity delivery | Instantaneous power delivered to the grid |
| Active tariff | Current low/normal tariff where available |
| Electricity used tariff 1–4 | Cumulative energy imported for each available tariff |
| Electricity delivered tariff 1–4 | Cumulative energy exported for each available tariff |
| Energy consumption (total) | Canonical cumulative electricity import |
| Energy production (total) | Canonical cumulative electricity export |
| Net electricity balance | Import minus export; informational and disabled by default |

Tariff 3 and tariff 4 are only applicable to variants that provide those registers. Some meters provide native cumulative import/export total registers instead of separate tariff registers.

### Directional phase power

The per-phase import/export sensors measure instantaneous power, not
cumulative energy. Valid zero power remains a numerical reading, even at 0 V.
A missing/invalid directional reading in an accepted telegram is `unknown`;
loss of communication or no current telegram is `unavailable`.
Choose only confirmed installed phases for your dashboard instead of hiding
valid readings through sensor availability. Belgian 3×230 V meters can report
a reference-phase zero. See [directional phase power](docs/sensors.md#directional-phase-power)
for details and limitations.

Individual calculated phase-current sensors normally estimate active current
using P/U. For verified Dutch DSMR 5 AM550-TD2.04 telegrams, four explicit
zero registers (V, A and both directional powers) permit a reported 0 A
convention at zero voltage. Aggregate estimates and other meter profiles
retain their existing behavior. See [phase current](docs/sensors.md#phase-current-and-derived-totals).

### Automatic cumulative electricity totals

The integration provides two separate canonical total sensors:

- **Energy consumption (total)** — total electricity imported from the grid.
- **Energy production (total)** — total electricity exported to the grid.

These totals are provided by the integration itself. You do not need to create template sensors, add tariff registers together in a helper, or subtract export from import to obtain the cumulative import/export values.

The integration follows these rules:

1. If the meter provides a native total register, that register is used.
2. If no native total is available and the selected DSMR variant supports tariff aggregation, the integration adds the applicable tariff registers.
3. A calculated total is available only when all required tariff readings are present and valid.
4. A missing or invalid tariff is not treated as zero. The total remains unavailable until the required readings are valid.
5. Import and export are calculated independently and remain separate sensors.

The supported tariff aggregation is:

| DSMR variant | Import/export tariffs used for a calculated total |
| --- | --- |
| `2.2`, `4`, `5`, `5B` | Tariff 1 + tariff 2 |
| `5L` | Native total when available; otherwise tariff 1 + tariff 2 |
| `5EONHU` | Native total when available; otherwise tariffs 1 + 2 + 3 + 4 |
| `5S`, `Q3D` | Native total register |

A native total register takes precedence when present. If that register is present but its value is invalid, the integration does not silently replace it with a tariff calculation.

The cumulative electricity tariff and total sensors use kWh, the Home Assistant energy device class, and the `total_increasing` state class. Their suggested display precision is three decimal places. Display precision is metadata for presentation; it does not change the underlying meter register.

### Gas, water, and heat meters

Compatible M-Bus devices are discovered from the telegram. Depending on the meter and available channel data, the integration can create separate devices and cumulative sensors for:

- Gas consumption.
- Water consumption.
- Heat energy.

M-Bus device discovery depends on the device type and channel information supplied by the telegram. Late gas identifiers can migrate an existing fallback entity without changing its entity ID; see [meter identification](docs/sensors.md#identification-fields-available-to-the-integration). A gas, water, or heat sensor is not guaranteed to be present on every installation.

### Diagnostic and phase sensors

The existing phase voltage sensors suggest zero display decimals for an exact
reported 0 V and one decimal otherwise. User settings take precedence; see
[phase voltage display precision](docs/sensors.md#phase-voltage-display-precision).

Where supported by the meter, additional entities can expose information such as:

- Instantaneous voltage on phases L1, L2, and L3.
- Instantaneous current on phases L1, L2, and L3.
- [Phases with current activity](docs/sensors.md#current-activity-phase-count):
  valid positive measured or calculated evidence, separate from the RMS-only count.
- Per-phase instantaneous power consumption and delivery.
- [Apparent power (VA)](docs/sensors.md#apparent-power) per phase and total
  for documented independent RMS voltage/current channels.
- Optional calculated phase, import, export, and combined current for DSMR 5
  telegrams with the required voltage and directional power registers.
  Individual phase entities are discovered even at 0 V and remain unavailable
  until valid positive voltage and power readings arrive.
- Optional sums of native phase currents, including totals classified by
  import or export power direction, on supported DSMR 5 meters.
- Short and long power-failure counts.
- Voltage sag and swell counts.
- Meter-specific maximum power/current thresholds.
- Frequency and power factor measurements on supported variants.
- Meter text messages.

Many diagnostic and phase sensors are disabled by default in Home Assistant. Enable the entities you need from the device's entity list. Availability and exact measurements depend on the meter's DSMR implementation.

Calculated current uses actual per-phase active power divided by reported
voltage, without rounding. It estimates the active component of current, not
measured RMS current. Native current totals add the reported phase magnitudes;
their directional totals classify each magnitude by the phase's active-power
direction. Verified whole-ampere Dutch DSMR 5 AM550-TD2.04 totals use exact
integers and suggest zero display decimals; other or uncertain meters keep
three decimals without rounding. After reload, an unidentified telegram
temporarily uses the three-decimal default until capability is re-established.
Saved contradictory evidence keeps the decimal default. User-selected
precision and units remain unchanged.
Neither kind of total is neutral current or a fuse rating. See
[current sensor calculations and limitations](docs/sensors.md#phase-current-and-derived-totals).

### Device organization

The integration keeps the electricity meter separate from discovered M-Bus devices. Gas, water, and heat entities are associated with their corresponding meter/channel rather than being presented as measurements of the electricity meter.

Entity IDs and unique IDs are maintained across updates. Avoid manually changing unique IDs; Home Assistant uses them to associate entities with their stored history and settings.

## Home Assistant Energy Dashboard

The integration exposes separate cumulative import and export sensors for use in the Energy Dashboard.

1. Open **Settings → Dashboards → Energy**.
2. Under **Grid consumption**, select **Energy consumption (total)** from the DSMR electricity meter.
3. If you send electricity back to the grid, under **Return to grid**, select **Energy production (total)**.
4. Save the Energy Dashboard configuration.

Use the cumulative total sensors, not the instantaneous power sensors or the informational net balance sensor.

Keep import and export separate. Do not select a net balance sensor as grid consumption or return-to-grid energy. The two canonical totals are designed to represent the energy drawn from and delivered to the grid independently.

If a total sensor is unavailable, check that the meter sends the required native total register or all tariff registers applicable to the selected DSMR version.

For more information, see the [Home Assistant Energy documentation](https://www.home-assistant.io/docs/energy/).

## Options

Open the integration's **Configure** action to change its options.

| Option | Default | Description |
| --- | ---: | --- |
| Minimum time between entity updates | 30 seconds | Minimum interval between published sensor updates. Set to `0` to disable the minimum interval. |

Changing an option reloads the config entry so that the new setting is applied.

## Troubleshooting

### The integration cannot connect

After a connection drops, DSMR waits 30 seconds before retrying. Reloading
the entry during this delay cancels the pending retry and starts a new reader.
See [P1 connectivity](docs/sensors.md#p1-connectivity) for the separate
telegram timeout.

- Confirm that the selected serial device or network host is correct.
- For a network connection, verify the reader's IP address, TCP port, and network reachability.
- For a serial connection, verify that the adapter is connected and that Home Assistant can access the device.
- Check whether another process is already reading from the P1 interface.
- Confirm that the selected DSMR version matches the meter.
- Check the Home Assistant logs for messages from the `dsmr` or `dsmr_parser` logger.

### The integration connects, but no sensors appear

- Confirm that the P1 reader is forwarding complete DSMR telegrams.
- Check that the selected DSMR version is correct.
- Verify that the telegram contains the OBIS registers expected from the meter.
- Remember that the integration creates entities only for measurements actually present and supported.
- For DSMR `5S`, successful configuration does not by itself prove that a telegram has been received. Check the reader and serial/TCP data path.

### A sensor is unavailable

- Check whether the corresponding register is present in the latest telegram.
- For calculated electricity totals, confirm that every tariff register required by the selected DSMR variant is present and contains a valid numeric value.
- A missing or invalid reading is intentionally not converted to zero.
- For M-Bus devices, check that the device is connected and its telegram data is being received.

### Energy Dashboard does not accept a sensor

Check that you selected the cumulative import or export total sensor, not an instantaneous measurement or the net balance. The integration declares the canonical total sensors as cumulative energy sensors in kWh. Allow Home Assistant to receive valid readings before troubleshooting historical statistics.

## Diagnostics and privacy

The integration supports Home Assistant's **Download diagnostics** action.

Diagnostics can help investigate connection, parser, and meter issues. Before returning the diagnostic data, the integration redacts the configured host and port, the config-entry unique ID, configured electricity/gas meter identifiers, and known equipment-identifier fields from serialized telegram data.

Do not post raw telegrams publicly. Telegrams can contain meter identifiers and other information that should not be shared. If you report an issue, review diagnostic output before attaching it and remove any remaining personal or identifying information.

## Reporting issues

See the [permanent repository issue overview (#72)](https://github.com/HiDiHo01/dsmr/issues/72)
for the open backlog and closed issue index before reporting new issues.

Before opening an issue:

1. Check the [existing issues](https://github.com/HiDiHo01/dsmr/issues).
2. Include your Home Assistant version, selected DSMR variant, connection type (serial or network), and a concise description of the problem.
3. State which expected sensor or register is missing and whether the meter sends it.
4. Attach relevant, reviewed diagnostics when useful. Do not include passwords, access tokens, public IP addresses, or unredacted meter identifiers.
5. Include relevant log messages from the `dsmr` or `dsmr_parser` logger, after reviewing them for sensitive information.

Please avoid posting complete unredacted DSMR telegrams.

## Development

The repository includes tests for config flow, integration setup, and sensor behavior.

On pull requests and pushes to `main`, the Python 3.14 workflow runs a
[DSMR smoke test](docs/development.md#dsmr-smoke-test) before Ruff and the
full test suite. It starts Home Assistant, loads DSMR, processes a telegram,
reloads the entry, verifies a new reading and shuts down without hardware.

Run the checks locally with the test dependencies installed.

```bash
python -m pip install -r requirements_test.txt
python -m pip check
PYTHONPATH=custom_components python -m pytest tests/test_phase_count.py::test_dsmr_smoke
ruff check .
PYTHONPATH=custom_components python -m pytest
```

The minimum supported Home Assistant Core version is 2026.12.2, declared in `hacs.json` and `requirements_test.txt`. CI validates the minimum and latest stable Core on Python 3.14; the interpreter used by CI is not a separate Python compatibility guarantee.

For implementation details and engineering guidance, see [AGENTS.md](AGENTS.md), [AI_POLICY.md](AI_POLICY.md), and [home-assistant.md](home-assistant.md).

## Documentation

- [Documentation index](docs/README.md)
- [Sensor reference](docs/sensors.md)
- [Development guide](docs/development.md)
- [Home Assistant integration architecture](home-assistant.md)
- [DSMR maintainer AI skill](.github/skills/dsmr-maintainer/SKILL.md)

## Links

- [Repository](https://github.com/HiDiHo01/dsmr)
- [Issues and feature requests](https://github.com/HiDiHo01/dsmr/issues)
- [DSMR parser](https://github.com/ndokter/dsmr_parser)
- [Home Assistant](https://www.home-assistant.io/)
- [Home Assistant Energy Dashboard](https://www.home-assistant.io/docs/energy/)
Validated Dutch equipment serials can identify electricity devices even when their physical model is unknown. See [meter identification](docs/sensors.md#identification-fields-available-to-the-integration).

The electricity meter can also report its [energized and reported phase channels](docs/sensors.md#number-of-phases).
[Meter-reported supervision limits](docs/sensors.md#maximum-current-per-phase) are shown when available (Belgian shared and Hungarian independent thresholds). Belgian threshold validation uses the reported eMUCS version where verified. These electronic settings are not physical fuse ratings. Automatic physical main-fuse acquisition is unsupported across the eight supported profiles with dsmr-parser 1.13.0. Use the separate confirmed physical connection configuration below; it never replaces the meter-reported supervision value.

Optional physical connection metadata can be recorded through DSMR Options. Choose the documented installed phase labels and common or individual main fuse ratings, or explicitly confirm a local Mijn Liander suggestion. If the meter or source changes while you select it, choose the source again. No automatic physical rating or phase assignment is inferred. Confirmed ratings appear as static diagnostic sensors even without a P1 telegram; separate [effective monitoring limits](docs/sensors.md#effective-monitoring-limits) combine applicable physical and electronic limits without modifying the existing meter-only electronic supervision entities. The [warning and load entities](docs/sensors.md#phase-load-and-pre-warnings) use the effective limit when physical ratings have been confirmed. See [physical connection configuration](docs/sensors.md#physical-connection-configuration). The [total main fuse ratings](docs/sensors.md#maximum-current-total) sensor sums only explicitly confirmed installed-phase ratings (for example 3 × 25 A = 75 A). The separate live electronic supervision total never substitutes for this physical aggregate.

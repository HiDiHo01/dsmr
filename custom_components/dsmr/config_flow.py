"""Config flow for DSMR integration."""

from __future__ import annotations

import asyncio
import os
from datetime import datetime
from functools import partial
from typing import Any

import serial
import serial.tools.list_ports
import voluptuous as vol
from dsmr_parser import obis_references as obis_ref
from dsmr_parser.clients.protocol import create_dsmr_reader, create_tcp_dsmr_reader
from dsmr_parser.clients.rfxtrx_protocol import (
    create_rfxtrx_dsmr_reader,
    create_rfxtrx_tcp_dsmr_reader,
)
from dsmr_parser.objects import DSMRObject
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_PROTOCOL, CONF_TYPE
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import selector

from .const import (
    CONF_DSMR_VERSION,
    CONF_SERIAL_ID,
    CONF_SERIAL_ID_GAS,
    CONF_TIME_BETWEEN_UPDATE,
    DEFAULT_TIME_BETWEEN_UPDATE,
    DOMAIN,
    DSMR_PROTOCOL,
    DSMR_VERSIONS,
    LOGGER,
    RFXTRX_DSMR_PROTOCOL,
)
from .liander_suggestion import (
    CapacitySuggestion,
    async_capacity_suggestions,
    matching_source,
)
from .meter_identification import identify_electricity_meter
from .physical_connection import (
    LIANDER_SOURCE,
    MANUAL_SOURCE,
    PHASES,
    PHYSICAL_CONNECTION,
    PhysicalConnection,
    configured_connection,
    format_rating,
    parse_rating,
    validate_connection,
    validate_phases,
)
from .pre_warning import ACTIVATION, HYSTERESIS, thresholds

CONF_MANUAL_PATH = "Enter Manually"


class DSMRConnection:
    """Test the connection to DSMR and receive telegram to read serial ids."""

    def __init__(
        self, host: str | None, port: int, dsmr_version: str, protocol: str
    ) -> None:
        """Initialize."""
        self._host = host
        self._port = port
        self._dsmr_version = dsmr_version
        self._protocol = protocol
        self._telegram: dict[str, DSMRObject] = {}
        self._equipment_identifier = obis_ref.EQUIPMENT_IDENTIFIER
        if dsmr_version == "5B":
            self._equipment_identifier = obis_ref.BELGIUM_EQUIPMENT_IDENTIFIER
        if dsmr_version in ("5L", "5EONHU"):
            self._equipment_identifier = obis_ref.LUXEMBOURG_EQUIPMENT_IDENTIFIER
        if dsmr_version == "Q3D":
            self._equipment_identifier = obis_ref.Q3D_EQUIPMENT_IDENTIFIER

    def equipment_identifier(self) -> str | None:
        """Equipment identifier."""
        if self._equipment_identifier in self._telegram:
            dsmr_object = self._telegram[self._equipment_identifier]
            identifier: str | None = getattr(dsmr_object, "value", None)
            return identifier
        return None

    def equipment_identifier_gas(self) -> str | None:
        """Equipment identifier gas."""
        if obis_ref.EQUIPMENT_IDENTIFIER_GAS in self._telegram:
            dsmr_object = self._telegram[obis_ref.EQUIPMENT_IDENTIFIER_GAS]
            identifier: str | None = getattr(dsmr_object, "value", None)
            return identifier
        return None

    def has_valid_telegram(self) -> bool:
        """Return whether a DSMR 5S telegram contains a message timestamp."""
        timestamp = self._telegram.get(obis_ref.P1_MESSAGE_TIMESTAMP)
        return isinstance(getattr(timestamp, "value", None), datetime)

    async def validate_connect(self, hass: HomeAssistant) -> bool:
        """Test if we can validate connection with the device."""

        def update_telegram(telegram: dict[str, DSMRObject]) -> None:
            if self._equipment_identifier in telegram:
                self._telegram = telegram
                transport.close()
            # Swedish meters have no equipment identifier
            timestamp = telegram.get(obis_ref.P1_MESSAGE_TIMESTAMP)
            if self._dsmr_version == "5S" and isinstance(
                getattr(timestamp, "value", None), datetime
            ):
                self._telegram = telegram
                transport.close()

        if self._host is None:
            if self._protocol == DSMR_PROTOCOL:
                create_reader = create_dsmr_reader
            else:
                create_reader = create_rfxtrx_dsmr_reader
            reader_factory = partial(
                create_reader,
                self._port,
                self._dsmr_version,
                update_telegram,
                loop=hass.loop,
            )
        else:
            if self._protocol == DSMR_PROTOCOL:
                create_reader = create_tcp_dsmr_reader
            else:
                create_reader = create_rfxtrx_tcp_dsmr_reader
            reader_factory = partial(
                create_reader,
                self._host,
                self._port,
                self._dsmr_version,
                update_telegram,
                loop=hass.loop,
            )

        try:
            transport, protocol = await asyncio.create_task(reader_factory())
        except (serial.SerialException, OSError):
            LOGGER.exception("Error connecting to DSMR")
            return False

        if transport:
            try:
                async with asyncio.timeout(30):
                    await protocol.wait_closed()
            except TimeoutError:
                # Close the transport after the connection timeout.
                transport.close()
                await protocol.wait_closed()
        return True


async def _validate_dsmr_connection(
    hass: HomeAssistant, data: dict[str, Any], protocol: str
) -> dict[str, str | None]:
    """Validate the user input allows us to connect."""
    conn = DSMRConnection(
        data.get(CONF_HOST),
        data[CONF_PORT],
        data[CONF_DSMR_VERSION],
        protocol,
    )

    if not await conn.validate_connect(hass):
        raise CannotConnect

    equipment_identifier = conn.equipment_identifier()
    equipment_identifier_gas = conn.equipment_identifier_gas()

    if data[CONF_DSMR_VERSION] == "5S" and not conn.has_valid_telegram():
        raise CannotCommunicate

    # Check only for equipment identifier in case no gas meter is connected
    if equipment_identifier is None and data[CONF_DSMR_VERSION] != "5S":
        raise CannotCommunicate

    return {
        CONF_SERIAL_ID: equipment_identifier,
        CONF_SERIAL_ID_GAS: equipment_identifier_gas,
    }


class DSMRFlowHandler(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for DSMR."""

    VERSION = 1

    _dsmr_version: str | None = None

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: ConfigEntry,
    ) -> DSMROptionFlowHandler:
        """Get the options flow for this handler."""
        return DSMROptionFlowHandler()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step when user initializes a integration."""
        if user_input is not None:
            user_selection = user_input[CONF_TYPE]
            if user_selection == "Serial":
                return await self.async_step_setup_serial()

            return await self.async_step_setup_network()

        list_of_types = ["Serial", "Network"]

        schema = vol.Schema({vol.Required(CONF_TYPE): vol.In(list_of_types)})
        return self.async_show_form(step_id="user", data_schema=schema)

    async def async_step_setup_network(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step when setting up network configuration."""
        errors: dict[str, str] = {}
        if user_input is not None:
            data = await self.async_validate_dsmr(user_input, errors)
            if not errors:
                return self.async_create_entry(
                    title=f"{data[CONF_HOST]}:{data[CONF_PORT]}", data=data
                )

        schema = vol.Schema(
            {
                vol.Required(CONF_HOST): str,
                vol.Required(CONF_PORT): int,
                vol.Required(CONF_DSMR_VERSION): vol.In(DSMR_VERSIONS),
            }
        )
        return self.async_show_form(
            step_id="setup_network",
            data_schema=schema,
            errors=errors,
        )

    async def async_step_setup_serial(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step when setting up serial configuration."""
        errors: dict[str, str] = {}
        if user_input is not None:
            user_selection = user_input[CONF_PORT]
            if user_selection == CONF_MANUAL_PATH:
                self._dsmr_version = user_input[CONF_DSMR_VERSION]
                return await self.async_step_setup_serial_manual_path()

            dev_path = await self.hass.async_add_executor_job(
                get_serial_by_id, user_selection
            )

            validate_data = {
                CONF_PORT: dev_path,
                CONF_DSMR_VERSION: user_input[CONF_DSMR_VERSION],
            }

            data = await self.async_validate_dsmr(validate_data, errors)
            if not errors:
                return self.async_create_entry(title=data[CONF_PORT], data=data)

        ports = await self.hass.async_add_executor_job(serial.tools.list_ports.comports)
        list_of_ports = {
            port.device: f"{port}, s/n: {port.serial_number or 'n/a'}"
            + (f" - {port.manufacturer}" if port.manufacturer else "")
            for port in ports
        }
        list_of_ports[CONF_MANUAL_PATH] = CONF_MANUAL_PATH

        schema = vol.Schema(
            {
                vol.Required(CONF_PORT): vol.In(list_of_ports),
                vol.Required(CONF_DSMR_VERSION): vol.In(DSMR_VERSIONS),
            }
        )
        return self.async_show_form(
            step_id="setup_serial",
            data_schema=schema,
            errors=errors,
        )

    async def async_step_setup_serial_manual_path(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Select path manually."""
        errors: dict[str, str] = {}
        if user_input is not None:
            validate_data = {
                CONF_PORT: user_input[CONF_PORT],
                CONF_DSMR_VERSION: self._dsmr_version,
            }

            data = await self.async_validate_dsmr(validate_data, errors)
            if not errors:
                return self.async_create_entry(title=data[CONF_PORT], data=data)

        schema = vol.Schema({vol.Required(CONF_PORT): str})
        return self.async_show_form(
            step_id="setup_serial_manual_path",
            data_schema=schema,
            errors=errors,
        )

    async def async_validate_dsmr(
        self, input_data: dict[str, Any], errors: dict[str, str]
    ) -> dict[str, Any]:
        """Validate dsmr connection and create data."""
        data = input_data

        try:
            try:
                protocol = DSMR_PROTOCOL
                info = await _validate_dsmr_connection(self.hass, data, protocol)
            except CannotCommunicate:
                protocol = RFXTRX_DSMR_PROTOCOL
                info = await _validate_dsmr_connection(self.hass, data, protocol)

            data = {**data, **info, CONF_PROTOCOL: protocol}

            if info[CONF_SERIAL_ID]:
                await self.async_set_unique_id(info[CONF_SERIAL_ID])
                self._abort_if_unique_id_configured()
        except CannotConnect:
            errors["base"] = "cannot_connect"
        except CannotCommunicate:
            errors["base"] = "cannot_communicate"

        return data


class DSMROptionFlowHandler(OptionsFlow):
    """Manage general settings and optional confirmed physical connection data."""

    def __init__(self) -> None:
        """Keep pending changes local to this flow until final confirmation."""
        self._pending: dict[str, Any] = {}
        self._phases: tuple[str, ...] = ()
        self._mode = "common"
        self._suggestion: CapacitySuggestion | None = None
        self._selected_meter_number: str | None = None

    def _save(self, connection: PhysicalConnection | None) -> ConfigFlowResult:
        """Commit normalized physical data and the pending general options."""
        data = dict(self._pending)
        data.pop(PHYSICAL_CONNECTION, None)
        if connection is not None:
            data[PHYSICAL_CONNECTION] = connection.as_options()
        return self.async_create_entry(title="", data=data)

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage existing options and choose whether to edit physical data."""
        errors: dict[str, str] = {}
        suggestions = async_capacity_suggestions(self.hass)
        actions = ["keep", "manual", "clear"]
        if suggestions:
            actions.append("liander")
        if user_input is not None:
            warning_settings = thresholds(user_input.get(ACTIVATION, 80), user_input.get(HYSTERESIS, 5))
            action = user_input.get("connection_action", "keep")
            if warning_settings is None:
                field = ACTIVATION if thresholds(user_input.get(ACTIVATION, 80), 0) is None else HYSTERESIS
                errors[field] = "invalid_thresholds"
            elif action not in actions:
                errors["connection_action"] = "invalid_connection"
            else:
                self._pending = dict(self._pending or self.config_entry.options)
                self._pending[ACTIVATION], self._pending[HYSTERESIS] = warning_settings
                if CONF_TIME_BETWEEN_UPDATE in user_input:
                    self._pending[CONF_TIME_BETWEEN_UPDATE] = user_input[CONF_TIME_BETWEEN_UPDATE]
                if action == "keep":
                    return self.async_create_entry(title="", data=self._pending)
                if action == "clear":
                    return self._save(None)
                if action == "liander":
                    return await self.async_step_liander_source()
                return await self.async_step_physical_phases()

        defaults = self._pending or self.config_entry.options
        return self.async_show_form(
            step_id="init",
            errors=errors,
            data_schema=vol.Schema(
                {
                    vol.Required(ACTIVATION, default=str(defaults.get(ACTIVATION, 80))): str,
                    vol.Required(HYSTERESIS, default=str(defaults.get(HYSTERESIS, 5))): str,
                    vol.Optional(
                        CONF_TIME_BETWEEN_UPDATE,
                        default=defaults.get(
                            CONF_TIME_BETWEEN_UPDATE, DEFAULT_TIME_BETWEEN_UPDATE
                        ),
                    ): vol.All(vol.Coerce(int), vol.Range(min=0)),
                    vol.Required("connection_action", default="keep"): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=actions, translation_key="connection_action"
                        )
                    ),
                }
            ),
        )

    async def async_step_physical_phases(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Require the actual installed phase labels and rating mode."""
        errors = {}
        previous = configured_connection(self.config_entry.options)
        defaults = list(previous.phases) if previous is not None else []
        mode = "individual" if previous and len({v for _, v in previous.ratings}) > 1 else "common"
        if user_input is not None:
            phases = validate_phases(user_input.get("phases"))
            selected_mode = user_input.get("rating_mode")
            if phases is None:
                errors["phases"] = "invalid_connection"
            elif selected_mode not in ("common", "individual"):
                errors["rating_mode"] = "invalid_connection"
            else:
                self._phases = phases
                self._mode = selected_mode
                return await self.async_step_physical_ratings()

        return self.async_show_form(
            step_id="physical_phases",
            errors=errors,
            data_schema=vol.Schema({
                vol.Required("phases", default=defaults): selector.SelectSelector(
                    selector.SelectSelectorConfig(options=list(PHASES), multiple=True)
                ),
                vol.Required("rating_mode", default=mode): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=["common", "individual"], translation_key="rating_mode"
                    )
                ),
            }),
        )

    async def async_step_physical_ratings(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Validate all relevant ratings and require explicit documentation confirmation."""
        errors = {}
        if user_input is not None:
            expected_fields = {"rating"} if self._mode == "common" else set(self._phases)
            supplied_fields = set(user_input) - {"confirm"}
            if supplied_fields != expected_fields:
                errors["base"] = "invalid_connection"
            for field in expected_fields:
                if parse_rating(user_input.get(field)) is None:
                    errors[field] = "invalid_connection"
            if user_input.get("confirm") is not True:
                errors["confirm"] = "confirmation_required"
            if not errors:
                ratings = {
                    phase: user_input["rating" if self._mode == "common" else phase]
                    for phase in self._phases
                }
                connection = validate_connection(self._phases, ratings, MANUAL_SOURCE)
                if connection is not None:
                    return self._save(connection)
                errors["base"] = "invalid_connection"

        previous = configured_connection(self.config_entry.options)
        saved = dict(previous.ratings) if previous is not None else {}
        fields = {}
        if self._mode == "common":
            values = {saved.get(phase) for phase in self._phases}
            if len(values) == 1 and None not in values:
                fields[vol.Required("rating", default=format_rating(next(iter(values))))] = str
            else:
                fields[vol.Required("rating")] = str
        else:
            for phase in self._phases:
                marker = vol.Required(phase, default=format_rating(saved[phase])) if phase in saved else vol.Required(phase)
                fields[marker] = str
        fields[vol.Required("confirm", default=False)] = bool
        return self.async_show_form(
            step_id="physical_ratings", errors=errors, data_schema=vol.Schema(fields)
        )

    def _current_meter_number(self) -> str | None:
        """Read only the current entry's supported Dutch electricity identifier."""
        if self.config_entry.data.get(CONF_DSMR_VERSION) not in {"2.2", "4", "5"}:
            return None
        runtime = getattr(self.config_entry, "runtime_data", None)
        meter = identify_electricity_meter(getattr(runtime, "telegram", None))
        return meter.equipment_identifier if meter is not None else None

    async def async_step_liander_source(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Require an explicit local source entity selection, even for one candidate."""
        suggestions = async_capacity_suggestions(self.hass)
        if not suggestions:
            return await self.async_step_init()
        errors = {}
        equipment_number = self._current_meter_number()
        if user_input is not None:
            selected = user_input.get("source_entity")
            if isinstance(selected, str) and selected in suggestions:
                self._suggestion = suggestions[selected]
                self._selected_meter_number = equipment_number
                return await self.async_step_liander_confirm()
            errors["source_entity"] = "source_changed"
        preferred = matching_source(suggestions, equipment_number)
        source_field = (
            vol.Required("source_entity", default=preferred)
            if preferred is not None else vol.Required("source_entity")
        )
        return self.async_show_form(
            step_id="liander_source",
            errors=errors,
            data_schema=vol.Schema({
                source_field: selector.EntitySelector(
                    selector.EntitySelectorConfig(include_entities=sorted(suggestions))
                ),
            }),
        )

    async def async_step_liander_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm the selected snapshot and exact installed phase labels."""
        if user_input is not None:
            action = user_input.get("source_action", "accept")
            if action == "keep":
                return self.async_create_entry(title="", data=self._pending)
            if action == "manual":
                return await self.async_step_physical_phases()

        proposal = self._suggestion
        if proposal is None:
            return await self.async_step_liander_source()
        current = async_capacity_suggestions(self.hass).get(proposal.entity_id)
        if (
            current is None
            or current.meter_number != proposal.meter_number
            or self._current_meter_number() != self._selected_meter_number
        ):
            self._suggestion = None
            return await self.async_step_liander_source()
        errors = {}
        if current != proposal:
            self._suggestion = current
            errors["base"] = "source_changed"
        elif user_input is not None:
            phases = validate_phases(user_input.get("phases"))
            if user_input.get("source_action", "accept") != "accept":
                errors["source_action"] = "invalid_connection"
            elif user_input.get("confirm") is not True:
                errors["confirm"] = "confirmation_required"
            elif phases is None or len(phases) != current.phase_count:
                errors["phases"] = "invalid_connection"
            else:
                connection = validate_connection(
                    phases, dict.fromkeys(phases, current.rating), LIANDER_SOURCE
                )
                if connection is not None:
                    return self._save(connection)
                errors["base"] = "invalid_connection"
        return self.async_show_form(
            step_id="liander_confirm",
            errors=errors,
            description_placeholders={
                "capacity": current.raw,
                "phase_count": str(current.phase_count),
                "rating": str(current.rating),
                "updated": current.updated,
            },
            data_schema=vol.Schema({
                vol.Required("source_action", default="accept"): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=["accept", "manual", "keep"], translation_key="source_action"
                    )
                ),
                vol.Required("phases", default=list(PHASES) if current.phase_count == 3 else []):
                    selector.SelectSelector(selector.SelectSelectorConfig(options=list(PHASES), multiple=True)),
                vol.Required("confirm", default=False): bool,
            }),
        )


def get_serial_by_id(dev_path: str) -> str:
    """Return a /dev/serial/by-id match for given device if available."""
    by_id = "/dev/serial/by-id"
    if not os.path.isdir(by_id):
        return dev_path

    for path in (entry.path for entry in os.scandir(by_id) if entry.is_symlink()):
        if os.path.realpath(path) == dev_path:
            return path
    return dev_path


class CannotConnect(HomeAssistantError):
    """Error to indicate we cannot connect."""


class CannotCommunicate(HomeAssistantError):
    """Error to indicate we cannot connect."""

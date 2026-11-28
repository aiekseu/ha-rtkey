"""Sign in through Rostelecom's SMS workflow and choose the entry door."""

import logging
from uuid import uuid4

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, SOURCE_REAUTH
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import ApiError, AuthError, KeyApi, positive_id
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)


def reference_id(value: object) -> str | None:
    """Normalize an opaque account or entrance identifier for comparisons."""
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return str(value)
    if isinstance(value, str):
        identifier = value.strip()
        if identifier and identifier != "0":
            return identifier
    return None


def child_records(record: dict, key: str):
    rows = record.get(key)
    if isinstance(rows, list):
        yield from (row for row in rows if isinstance(row, dict))


def available_flats(account: dict) -> dict[str, tuple[str, str]]:
    if not isinstance(account.get("buildings"), list):
        raise ApiError("Ростелеком не вернул список домов")
    flats = {}
    for building in child_records(account, "buildings"):
        address = building.get("numbering")
        address = address if isinstance(address, str) else ""
        for entrance in child_records(building, "entrances"):
            entrance_id = reference_id(entrance.get("id"))
            if entrance_id is None:
                continue
            for floor in child_records(entrance, "floors"):
                for flat in child_records(floor, "flats"):
                    try:
                        flat_id = str(positive_id(flat.get("id")))
                    except ApiError:
                        continue
                    apartment = flat.get("name") or flat_id
                    label = f"кв. {apartment}"
                    flats[flat_id] = (f"{address}, {label}" if address else label, entrance_id)
    return flats


def available_doors(devices: list) -> dict[str, tuple[str, str]]:
    doors = {}
    for device in devices:
        if not isinstance(device, dict) or device.get("is_active") is False:
            continue
        entrance = reference_id(device.get("entrance"))
        if entrance is None:
            continue
        try:
            door_id = str(positive_id(device.get("id")))
        except ApiError:
            continue
        name = device.get("name_by_user") or device.get("name_by_company") or "Домофон"
        doors[door_id] = (f"{name} ({door_id})", entrance)
    return doors


class RostelecomKeyConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_reauth(self, entry_data):
        return await self.async_step_user()

    async def async_step_user(self, user_input=None):
        if self.source != SOURCE_REAUTH:
            await self.async_set_unique_id(DOMAIN)
            self._abort_if_unique_id_configured()
        errors = {}
        if user_input is not None:
            self.api = KeyApi(async_get_clientsession(self.hass), str(uuid4()))
            try:
                self.code_id = await self.api.send_sms(user_input["phone"].strip())
            except ApiError as err:
                _LOGGER.warning("Запрос SMS Ростелеком Ключ: %s", err)
                errors["base"] = "cannot_connect"
            else:
                return await self.async_step_sms()
        return self.async_show_form(
            step_id="user", data_schema=vol.Schema({vol.Required("phone"): str}), errors=errors,
        )

    async def async_step_sms(self, user_input=None):
        errors = {}
        if user_input is not None:
            try:
                await self.api.login(self.code_id, user_input["code"].strip())
            except AuthError:
                errors["base"] = "invalid_auth"
            except ApiError as err:
                _LOGGER.warning("Проверка SMS Ростелеком Ключ: %s", err)
                errors["base"] = "sms_failed"
            else:
                return await self.async_step_account({})
        return self.async_show_form(
            step_id="sms", data_schema=vol.Schema({vol.Required("code"): str}), errors=errors,
        )

    async def async_step_account(self, user_input=None):
        errors = {}
        if user_input is not None:
            error_key = "account_unavailable"
            try:
                account = await self.api.account()
                account_id = reference_id(account.get("id"))
                if account_id is None:
                    raise ApiError("Ростелеком не вернул идентификатор учётной записи")
                self.flats = available_flats(account)
                error_key = "doors_unavailable"
                self.doors = available_doors(await self.api.intercoms())
            except AuthError:
                return self.async_abort(reason="session_rejected")
            except ApiError as err:
                _LOGGER.warning("Загрузка данных Ростелеком Ключ (%s): %s", error_key, err)
                errors["base"] = error_key
            else:
                return await self.async_account_loaded(account_id)
        return self.async_show_form(
            step_id="account", data_schema=vol.Schema({}), errors=errors,
        )

    async def async_account_loaded(self, account_id: str):
        auth = {"token": self.api.token, "device_id": self.api.device_id, "account_id": account_id}
        if self.source == SOURCE_REAUTH:
            entry = self._get_reauth_entry()
            if (
                account_id != reference_id(entry.data["account_id"])
                or not self._matches(str(entry.data["flat_id"]), str(entry.data["door_id"]))
            ):
                return self.async_abort(reason="selection_unavailable")
            return self.async_update_reload_and_abort(entry, data_updates=auth)
        flat_entrances = {entrance for _, entrance in self.flats.values()}
        if not any(entrance in flat_entrances for _, entrance in self.doors.values()):
            return self.async_abort(reason="selection_unavailable")
        self.auth = auth
        return await self.async_step_door()

    def _matches(self, flat, door):
        return flat in self.flats and door in self.doors and self.flats[flat][1] == self.doors[door][1]

    async def async_step_door(self, user_input=None):
        if user_input is not None and self._matches(user_input["flat"], user_input["door"]):
            return self.async_create_entry(
                title="Ростелеком Ключ",
                data={
                    **self.auth,
                    "flat_id": positive_id(user_input["flat"]),
                    "door_id": positive_id(user_input["door"]),
                },
            )
        return self.async_show_form(
            step_id="door",
            data_schema=vol.Schema({
                vol.Required("flat"): vol.In({key: label for key, (label, _) in self.flats.items()}),
                vol.Required("door"): vol.In({key: label for key, (label, _) in self.doors.items()}),
            }),
            errors={"base": "wrong_entrance"} if user_input is not None else {},
        )

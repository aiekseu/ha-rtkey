"""Sign in through Rostelecom's SMS workflow and choose the entry door."""

import logging
from datetime import datetime, timezone
from uuid import uuid4

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, SOURCE_REAUTH
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import ApiError, AuthError, KeyApi, parse_time, positive_id
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)


def reference_id(value: object) -> str | None:
    """Normalize an account identifier for comparisons."""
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


def available_flats(account: dict) -> dict[str, str]:
    flats = {}
    for building in child_records(account, "buildings"):
        address = building.get("numbering")
        address = address if isinstance(address, str) else ""
        for entrance in child_records(building, "entrances"):
            for floor in child_records(entrance, "floors"):
                for flat in child_records(floor, "flats"):
                    try:
                        flat_id = str(positive_id(flat.get("id")))
                    except ApiError:
                        continue
                    apartment = flat.get("name") or flat_id
                    label = f"кв. {apartment}"
                    flats[flat_id] = f"{address}, {label}" if address else label
    return flats


def available_doors(devices: list) -> dict[str, str]:
    doors = {}
    for device in devices:
        if not isinstance(device, dict) or device.get("is_active") is False:
            continue
        try:
            door_id = str(positive_id(device.get("id")))
        except ApiError:
            continue
        name = device.get("name_by_user") or device.get("name_by_company") or "Домофон"
        doors[door_id] = f"{name} ({door_id})"
    return doors


def flats_from_codes(codes: list, account_id: str, doors: dict[str, str], now: datetime):
    """Recover the apartment and its doors from this account's active guest codes."""
    flats: dict[str, str] = {}
    flat_doors: dict[str, set[str]] = {}
    for code in codes:
        if not isinstance(code, dict) or code.get("type") != "temporary":
            continue
        owner, flat = code.get("owner"), code.get("flat")
        if not isinstance(owner, dict) or reference_id(owner.get("id")) != account_id:
            continue
        if not isinstance(flat, dict):
            continue
        try:
            flat_id = str(positive_id(flat.get("id")))
            if not parse_time(code.get("begin_at")) <= now < parse_time(code.get("expires_at")):
                continue
        except ApiError:
            continue
        matched = set()
        for status in child_records(code, "statuses"):
            device = status.get("device")
            if status.get("status") != "loaded" or not isinstance(device, dict):
                continue
            door_id = str(device.get("id"))
            if door_id in doors:
                matched.add(door_id)
        if matched:
            flats[flat_id] = f"кв. {flat.get('number') or flat_id}"
            flat_doors.setdefault(flat_id, set()).update(matched)
    return flats, flat_doors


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
                self.flat_doors = None
                if self.source != SOURCE_REAUTH:
                    if not self.doors:
                        error_key = "no_doors"
                        raise ApiError("Ростелеком не вернул активных домофонов")
                    if not self.flats:
                        error_key = "codes_unavailable"
                        self.flats, self.flat_doors = flats_from_codes(
                            await self.api.codes(), account_id, self.doors, datetime.now(timezone.utc),
                        )
                        if not self.flats:
                            error_key = "no_flats"
                            raise ApiError("Квартира отсутствует и в профиле, и в активных гостевых кодах")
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
                or str(entry.data["door_id"]) not in self.doors
                or (self.flats and str(entry.data["flat_id"]) not in self.flats)
            ):
                return self.async_abort(reason="selection_unavailable")
            return self.async_update_reload_and_abort(entry, data_updates=auth)
        self.auth = auth
        return await self.async_step_door()

    def _matches(self, flat, door):
        return (
            flat in self.flats and door in self.doors
            and (self.flat_doors is None or door in self.flat_doors.get(flat, ()))
        )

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
                vol.Required("flat"): vol.In(self.flats),
                vol.Required("door"): vol.In(self.doors),
            }),
            errors={"base": "door_not_linked"} if user_input is not None else {},
        )

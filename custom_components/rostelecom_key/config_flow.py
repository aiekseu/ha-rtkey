"""Sign in through Rostelecom's SMS workflow and choose the entry door."""

from uuid import uuid4

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, SOURCE_REAUTH
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import ApiError, AuthError, KeyApi, positive_id
from .const import DOMAIN


def available_flats(account: dict) -> dict[str, tuple[str, int]]:
    flats = {}
    for building in account["buildings"]:
        address = building.get("numbering")
        address = address if isinstance(address, str) else ""
        for entrance in building["entrances"]:
            entrance_id = positive_id(entrance["id"])
            for floor in entrance["floors"]:
                for flat in floor["flats"]:
                    flat_id = str(positive_id(flat["id"]))
                    apartment = flat.get("name") or flat_id
                    label = f"кв. {apartment}"
                    flats[flat_id] = (f"{address}, {label}" if address else label, entrance_id)
    return flats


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
            except ApiError:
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
                account = await self.api.account()
                account_id = positive_id(account["id"])
                self.flats = available_flats(account)
                self.doors = {}
                for door in await self.api.intercoms():
                    if door.get("is_active") is False:
                        continue
                    door_id = str(positive_id(door["id"]))
                    name = door.get("name_by_user") or door.get("name_by_company") or "Домофон"
                    self.doors[door_id] = (f"{name} ({door_id})", positive_id(door["entrance"]))
            except AuthError:
                errors["base"] = "invalid_auth"
            except (ApiError, KeyError, TypeError, AttributeError):
                errors["base"] = "cannot_connect"
            else:
                auth = {"token": self.api.token, "device_id": self.api.device_id, "account_id": account_id}
                if self.source == SOURCE_REAUTH:
                    entry = self._get_reauth_entry()
                    if (
                        account_id != entry.data["account_id"]
                        or not self._matches(str(entry.data["flat_id"]), str(entry.data["door_id"]))
                    ):
                        return self.async_abort(reason="selection_unavailable")
                    return self.async_update_reload_and_abort(entry, data_updates=auth)
                if not self.flats or not self.doors:
                    return self.async_abort(reason="selection_unavailable")
                self.auth = auth
                return await self.async_step_door()
        return self.async_show_form(
            step_id="sms", data_schema=vol.Schema({vol.Required("code"): str}), errors=errors,
        )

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

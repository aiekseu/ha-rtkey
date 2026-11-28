"""Rotate a guest code at local midnight and expose it only to HA admins."""

from pathlib import Path

import logging
import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.components.http import StaticPathConfig
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .api import ApiError, AuthError, KeyApi
from .const import CARD_URL, DOMAIN
from .guest import GuestCodes

_LOGGER = logging.getLogger(__name__)


async def async_setup(hass, config):
    card_path = Path(__file__).parent / "frontend" / "guest-code-card.js"
    await hass.http.async_register_static_paths([StaticPathConfig(CARD_URL, str(card_path), False)])
    websocket_api.async_register_command(hass, async_card_command)
    return True


async def async_setup_entry(hass, entry):
    api = KeyApi(async_get_clientsession(hass), entry.data["device_id"], entry.data["token"])
    store = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}")
    runtime = GuestCodes(api, entry.data["flat_id"], entry.data["door_id"], store, dt_util.now)
    await runtime.restore()
    entry.runtime_data = runtime

    last_error = None

    async def scheduled_rotation(_now=None):
        nonlocal last_error
        try:
            await runtime.rotate(automatic=True)
        except AuthError as err:
            entry.async_start_reauth(hass)
            if last_error != str(err):
                _LOGGER.warning("Обновление гостевого кода: требуется повторный вход")
            last_error = str(err)
        except ApiError as err:
            if last_error != str(err):
                _LOGGER.warning("Обновление гостевого кода: %s", err)
            last_error = str(err)
        else:
            last_error = None

    # The first run is at midnight. Subsequent quarter-hours recover a missed
    # midnight or a failed read, without repeating a mutation attempted that day.
    entry.async_on_unload(async_track_time_change(
        hass, scheduled_rotation, minute=[0, 15, 30, 45], second=0,
    ))
    entry.async_create_background_task(hass, scheduled_rotation(), "rostelecom_key_daily_code")
    return True


async def async_unload_entry(hass, entry):
    return True


async def async_remove_entry(hass, entry):
    await Store(hass, 1, f"{DOMAIN}.{entry.entry_id}").async_remove()


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/guest_card",
    vol.Required("operation"): vol.In(("status", "rotate", "open")),
})
@websocket_api.require_admin
@websocket_api.async_response
async def async_card_command(hass, connection, msg):
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    if len(entries) != 1:
        connection.send_error(msg["id"], "not_loaded", "Подключите «Ростелеком Ключ» в настройках")
        return
    entry = entries[0]
    runtime = entry.runtime_data
    operation = msg["operation"]
    try:
        if operation == "open":
            await runtime.api.open_door(runtime.door_id)
            connection.send_result(msg["id"])
            return
        code = await (runtime.rotate(automatic=False) if operation == "rotate" else runtime.current())
    except AuthError:
        entry.async_start_reauth(hass)
        connection.send_error(msg["id"], "reauth_required", "Нужно заново войти в «Ростелеком Ключ»")
    except ApiError as err:
        connection.send_error(msg["id"], "request_failed", str(err))
    else:
        result = {"code": code.value, "expires_at": code.expires_at.isoformat()} if code else {}
        connection.send_result(msg["id"], result)

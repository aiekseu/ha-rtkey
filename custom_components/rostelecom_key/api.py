"""Authenticated operations for the account's own intercoms."""

from __future__ import annotations

import json
from datetime import datetime

from aiohttp import ClientError, ClientSession, ClientTimeout

HOUSEHOLD = "https://household.key.rt.ru/api"
AUTH = "https://keyapis.key.rt.ru/identity/api/v1/authorization"
MAX_BODY = 1024 * 1024


class ApiError(Exception):
    """An unsuccessful or unexpected response with no user data in the error."""


class AuthError(ApiError):
    """An expired session or rejected SMS code."""


def positive_id(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ApiError("Некорректный идентификатор")
    try:
        number = int(value)
    except ValueError:
        raise ApiError("Некорректный идентификатор") from None
    if number <= 0:
        raise ApiError("Некорректный идентификатор")
    return number


class KeyApi:
    def __init__(self, session: ClientSession, device_id: str, token: str = ""):
        self.session = session
        self.device_id = device_id
        self.token = token

    async def _request(
        self, method: str, url: str, status: int, *, payload=None, sms=False, read=False
    ):
        headers = {"X-Device-Id": self.device_id, "Accept": "application/json"}
        if sms:
            headers.update({
                "Authorization": "Bearer",
                "Content-Type": "text/plain;charset=UTF-8",
                "Origin": "https://key.rt.ru",
                "Referer": "https://key.rt.ru/",
            })
        else:
            headers["Authorization"] = f"Bearer {self.token}"
        try:
            async with self.session.request(
                method,
                url,
                headers=headers,
                data=json.dumps(payload) if sms else None,
                json=None if sms else payload,
                allow_redirects=False,
                timeout=ClientTimeout(total=15),
            ) as response:
                if response.status == 401:
                    raise AuthError("Ростелеком отклонил авторизацию")
                if response.status != status:
                    raise ApiError(f"Ростелеком вернул HTTP {response.status}")
                if not read:
                    return None
                body = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    body.extend(chunk)
                    if len(body) > MAX_BODY:
                        raise ApiError("Слишком большой ответ Ростелекома")
                result = json.loads(body)
                if not isinstance(result, dict) or result.get("error"):
                    raise ApiError("Ростелеком не подтвердил запрос")
                data = result["data"]
                if not isinstance(data, dict):
                    raise ApiError("Неожиданный ответ Ростелекома")
                return data
        except (ClientError, TimeoutError, ValueError, KeyError) as err:
            raise ApiError(f"Не удалось получить ответ Ростелекома ({type(err).__name__})") from None

    async def send_sms(self, phone: str) -> str:
        data = await self._request(
            "POST", f"{AUTH}/send_code", 200, payload={"phoneNumber": phone}, sms=True, read=True
        )
        code_id = data.get("codeId")
        if not isinstance(code_id, str) or not code_id:
            raise ApiError("Ростелеком не вернул идентификатор SMS")
        return code_id

    async def login(self, code_id: str, code: str) -> None:
        data = await self._request(
            "POST", f"{AUTH}/login", 200, payload={"codeId": code_id, "code": code}, sms=True, read=True
        )
        token = data.get("accessToken")
        if not isinstance(token, str) or not token:
            raise AuthError("Ростелеком не выдал токен")
        self.token = token

    async def account(self) -> dict:
        return await self._request("GET", f"{HOUSEHOLD}/v3/app/users/current", 200, read=True)

    async def intercoms(self) -> list:
        data = await self._request("GET", f"{HOUSEHOLD}/v2/app/devices/intercom", 200, read=True)
        doors = data.get("devices")
        if not isinstance(doors, list):
            raise ApiError("Ростелеком не вернул список домофонов")
        return doors

    async def codes(self) -> list:
        data = await self._request("GET", f"{HOUSEHOLD}/v3/app/devices/codes", 200, read=True)
        items = data.get("items")
        if not isinstance(items, list) or data.get("total") != len(items):
            raise ApiError("Ростелеком вернул неполный список кодов")
        return items

    async def generate(self, flat_id: int, door_id: int) -> None:
        await self._request(
            "POST", f"{HOUSEHOLD}/v3/app/codes/generate", 202,
            payload={"flat_id": flat_id, "devices_ids": [door_id]},
        )

    async def delete(self, flat_id: int) -> None:
        await self._request("DELETE", f"{HOUSEHOLD}/v2/app/flats/{positive_id(flat_id)}/intercode", 204)

    async def open_door(self, door_id: int) -> None:
        await self._request("POST", f"{HOUSEHOLD}/v2/app/devices/{positive_id(door_id)}/open", 200)


def parse_time(value: object) -> datetime:
    try:
        date = datetime.fromisoformat(value)
    except (ValueError, TypeError):
        raise ApiError("Ростелеком вернул некорректное время") from None
    if date.utcoffset() is None:
        raise ApiError("Время в ответе Ростелекома не содержит часовой пояс")
    return date

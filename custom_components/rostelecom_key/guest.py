"""Selection and rotation of one temporary code for the selected door."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime

from .api import ApiError, KeyApi, parse_time, positive_id


@dataclass(frozen=True)
class GuestCode:
    id: int
    value: str
    created_at: datetime
    begins_at: datetime
    expires_at: datetime
    doors: frozenset[int]
    is_loaded: bool


def active_codes(items: list, flat_id: int, now: datetime) -> list[GuestCode]:
    """Ignore emergency and permanent codes. Fail closed on ambiguous temporary codes."""
    active = []
    for item in items:
        if not isinstance(item, dict):
            raise ApiError("Не удалось проверить список гостевых кодов")
        if item.get("type") != "temporary":
            continue
        flat = item.get("flat")
        if not isinstance(flat, dict):
            raise ApiError("Не удалось определить квартиру гостевого кода")
        if positive_id(flat.get("id")) != flat_id:
            continue
        expires_at = parse_time(item.get("expires_at"))
        if expires_at <= now:
            continue
        statuses = item.get("statuses")
        if not isinstance(statuses, list):
            raise ApiError("Не удалось определить двери гостевого кода")
        doors = set()
        loaded = []
        for status in statuses:
            if not isinstance(status, dict) or not isinstance(status.get("device"), dict):
                raise ApiError("Не удалось определить двери гостевого кода")
            doors.add(positive_id(status["device"].get("id")))
            loaded.append(status.get("status") == "loaded")
        value = item.get("code")
        if not isinstance(value, str) or len(value) != 5 or not value.isascii() or not value.isdecimal():
            raise ApiError("Ростелеком вернул неожиданный формат гостевого кода")
        active.append(GuestCode(
            positive_id(item.get("id")), value, parse_time(item.get("created_at")),
            parse_time(item.get("begin_at")), expires_at, frozenset(doors),
            bool(loaded) and all(loaded),
        ))
    return active


class GuestCodes:
    def __init__(self, api: KeyApi, flat_id: int, door_id: int, store, now):
        self.api = api
        self.flat_id = flat_id
        self.door_id = door_id
        self.store = store
        self.now = now
        self.lock = asyncio.Lock()
        self.last_day = ""
        self.last_attempt = 0

    async def restore(self) -> None:
        data = await self.store.async_load() or {}
        self.last_day = data.get("day", "")
        self.last_attempt = data.get("attempt", 0)

    async def _save_attempt(self, day: str, attempted_at: float) -> None:
        await self.store.async_save({"day": day, "attempt": attempted_at})
        self.last_day = day
        self.last_attempt = attempted_at

    async def _active(self) -> list[GuestCode]:
        return active_codes(await self.api.codes(), self.flat_id, self.now())

    async def _current(self) -> GuestCode | None:
        active = await self._active()
        if not active:
            return None
        if len(active) != 1 or active[0].doors != {self.door_id}:
            raise ApiError("Для квартиры уже есть код с другим набором дверей или выпуск ещё не завершён")
        if active[0].begins_at > self.now():
            raise ApiError("Для квартиры уже запланирован гостевой код")
        return active[0]

    async def current(self) -> GuestCode | None:
        async with self.lock:
            codes = [
                code for code in await self._active()
                if self.door_id in code.doors and code.is_loaded and code.begins_at <= self.now()
            ]
            if len(codes) > 1:
                raise ApiError("Ростелеком вернул несколько активных кодов для этой двери")
            return codes[0] if codes else None

    async def rotate(self, *, automatic: bool) -> GuestCode | None:
        async with self.lock:
            now = self.now()
            day = now.date().isoformat()
            if automatic and self.last_day == day:
                return None
            if now.timestamp() - self.last_attempt < 120:
                if automatic:
                    return None
                raise ApiError("Дождитесь завершения предыдущей попытки выпуска")

            previous = await self._current()
            if automatic and previous and previous.created_at.astimezone(now.tzinfo).date() == now.date():
                await self._save_attempt(day, self.last_attempt)
                return previous
            if previous and not previous.is_loaded:
                raise ApiError("Предыдущий код ещё не загружен в домофон")

            # Reserve the attempt before either mutation. A timeout or restart must
            # not repeat the POST or revoke a code the previous POST just issued.
            await self._save_attempt(day, now.timestamp())
            if previous:
                await self.api.delete(self.flat_id)
                await self._wait_for_code(removed=True)
            await self.api.generate(self.flat_id, self.door_id)
            created = await self._wait_for_code(removed=False)
            await self._save_attempt(day, 0)
            return created

    async def _wait_for_code(self, *, removed: bool) -> GuestCode | None:
        for _ in range(6):
            await asyncio.sleep(3)
            code = await self._current()
            if removed and code is None:
                return None
            if not removed and code is not None and code.is_loaded:
                return code
        raise ApiError("Ростелеком ещё не подтвердил изменение гостевого кода")

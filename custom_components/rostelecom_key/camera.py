"""Share one on-demand, video-only camera preview among dashboard clients."""

from __future__ import annotations

import asyncio
from base64 import b64encode
from collections.abc import Callable
from time import monotonic

from aiohttp import ClientError, ClientTimeout

from .api import ApiError, AuthError, KeyApi

FPS = 4
RETRY_DELAY = 60
MAX_FRAME_SIZE = 512 * 1024


async def read_frame(reader: asyncio.StreamReader) -> bytes:
    """Read a single JPEG from FFmpeg's multipart output."""
    if await reader.readline() != b"--ffmpeg\r\n":
        raise ApiError("Видеопоток камеры прервался")
    size = 0
    # FFmpeg sends Content-Type, Content-Length and an empty line.
    for _ in range(3):
        line = await reader.readline()
        if line == b"\r\n":
            break
        if line.lower().startswith(b"content-length:"):
            try:
                size = int(line.split(b":", 1)[1])
            except ValueError:
                raise ApiError("Камера вернула недопустимый кадр") from None
    else:
        raise ApiError("Камера вернула недопустимый кадр")
    if not 0 < size <= MAX_FRAME_SIZE:
        raise ApiError("Камера вернула недопустимый кадр")
    frame = await reader.readexactly(size)
    if await reader.readexactly(2) != b"\r\n":
        raise ApiError("Камера вернула недопустимый кадр")
    return frame


async def feed_video(content, stdin: asyncio.StreamWriter) -> None:
    try:
        async for chunk in content.iter_chunked(64 * 1024):
            stdin.write(chunk)
            await stdin.drain()
    finally:
        stdin.close()


class CameraPreview:
    def __init__(self, api: KeyApi, door_id: int, binary: str, reauth: Callable[[], None]):
        self.api = api
        self.door_id = door_id
        self.binary = binary
        self.reauth = reauth
        self.listeners: set[Callable[[dict], None]] = set()
        self.task: asyncio.Task | None = None
        self.latest: dict | None = None
        self.closed = False
        self.retry_at = 0.0

    def subscribe(self, listener: Callable[[dict], None]) -> Callable[[], None]:
        self.listeners.add(listener)
        if self.latest is not None:
            listener(self.latest)
        self._start()

        def unsubscribe() -> None:
            self.listeners.discard(listener)
            if not self.listeners and self.task is not None:
                self.latest = None
                if not self.task.cancelling():
                    self.task.cancel()

        return unsubscribe

    def _start(self) -> None:
        if self.closed or not self.listeners or self.task is not None:
            return
        self.task = asyncio.create_task(self._run())
        self.task.add_done_callback(self._finished)

    def _finished(self, task: asyncio.Task) -> None:
        self.task = None
        if task.cancelled():
            self._start()
        elif task.exception() is not None:
            self._publish({"message": "Не удалось обработать видео камеры"})

    async def close(self) -> None:
        self.closed = True
        self._publish({"message": "Интеграция перезагружается", "closed": True})
        self.listeners.clear()
        if self.task is not None:
            if not self.task.cancelling():
                self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)

    def _publish(self, event: dict) -> None:
        self.latest = event
        for listener in tuple(self.listeners):
            listener(event)

    async def _run(self) -> None:
        while True:
            await asyncio.sleep(max(0, self.retry_at - monotonic()))
            try:
                url = await self.api.camera_source(self.door_id)
                if url is None:
                    message = "Для выбранного домофона камера недоступна"
                else:
                    await self._receive(url)
                    message = "Видеопоток камеры завершился"
            except AuthError:
                self.reauth()
                message = "Нужно заново войти в «Ростелеком Ключ»"
            except ApiError as err:
                message = str(err)
            except (ClientError, OSError, ValueError, TimeoutError, asyncio.IncompleteReadError):
                message = "Не удалось получить изображение с камеры"
            self.retry_at = monotonic() + RETRY_DELAY
            self._publish({"message": message})

    async def _receive(self, url: str) -> None:
        # aiohttp owns the HTTPS connection. FFmpeg has access only to local pipes.
        timeout = ClientTimeout(total=None, connect=10, sock_read=15)
        async with self.api.session.get(url, allow_redirects=False, timeout=timeout) as response:
            if response.status != 200:
                raise ApiError(f"Камера вернула HTTP {response.status}")
            process = await asyncio.create_subprocess_exec(
                self.binary, "-hide_banner", "-loglevel", "error", "-nostdin",
                "-protocol_whitelist", "pipe", "-f", "mp4", "-i", "pipe:0",
                "-map", "0:v:0", "-an", "-sn", "-dn",
                "-vf", f"fps={FPS},scale=w='min(480,iw)':h=-2",
                "-c:v", "mjpeg", "-q:v", "7", "-f", "mpjpeg", "pipe:1",
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            feeder = asyncio.create_task(feed_video(response.content, process.stdin))
            try:
                next_frame_at = 0.0
                while True:
                    frame = await asyncio.wait_for(read_frame(process.stdout), timeout=20)
                    # The MP4 arrives in fragments. Pace their frames even if several
                    # become available together, using pipe backpressure to bound buffering.
                    await asyncio.sleep(max(0, next_frame_at - monotonic()))
                    self._publish({"image": b64encode(frame).decode("ascii")})
                    next_frame_at = monotonic() + 1 / FPS
            finally:
                feeder.cancel()
                process.stdin.close()
                if process.returncode is None:
                    try:
                        process.kill()
                    except ProcessLookupError:
                        pass
                await asyncio.gather(feeder, process.wait(), return_exceptions=True)

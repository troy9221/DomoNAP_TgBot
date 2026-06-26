"""
WebSocket-клиент для получения push-уведомлений от DomoNAP.

Подключается к SignalR-хабу DomoNAP через WebSocket и обрабатывает
входящие события (звонки в домофон и др.).
"""

import json
import logging
import asyncio
import aiohttp
from random import randint
from typing import Callable, Optional, Awaitable

logger = logging.getLogger(__name__)

WS_MESSAGE_END = "\x1e"
WS_HANDSHAKE_MESSAGE = '{"protocol":"json","version":1}' + WS_MESSAGE_END
WS_URL = "wss://api.domonap.ru/notificationHub/?id="
PHOTO_URL = "https://s3-api.domonap.ru/snapshot/"


class WebSocketNotifier:
    """Управляет WebSocket-подключением к DomoNAP для получения push-уведомлений."""

    def __init__(
        self,
        api,  # DomonapAPI instance
        on_incoming_call: Callable[[dict], Awaitable[None]],
        user_id: int,
    ):
        self.api = api
        self.on_incoming_call = on_incoming_call
        self.user_id = user_id
        self._ws: Optional[aiohttp.ClientWebSocketResponse] = None
        self._session: Optional[aiohttp.ClientSession] = None
        self._stop_event = asyncio.Event()
        self._reconnect_delay: int = 1
        self._max_reconnect: int = 10
        self._connected: bool = False
        self._task: Optional[asyncio.Task] = None

    @property
    def connected(self) -> bool:
        return self._connected

    async def start(self) -> None:
        """Запустить WebSocket-подключение (с автоматическим переподключением)."""
        self._stop_event.clear()
        while not self._stop_event.is_set():
            try:
                await self._connect_and_run()
            except asyncio.CancelledError:
                raise
            except aiohttp.WSServerHandshakeError as e:
                if e.status == 401:
                    logger.error("WS 401 Unauthorized for user %d", self.user_id)
                else:
                    logger.debug("WS handshake error for user %d: %s", self.user_id, e)
            except Exception as e:
                logger.warning("WS error for user %d: %s", self.user_id, e)

            if self._stop_event.is_set():
                break

            await asyncio.sleep(self._reconnect_delay)
            self._reconnect_delay = min(
                randint(self._reconnect_delay, self._reconnect_delay + 2),
                self._max_reconnect,
            )

    async def stop(self) -> None:
        """Остановить WebSocket-подключение."""
        self._stop_event.set()
        if self._ws is not None and not self._ws.closed:
            try:
                await self._ws.close()
            except Exception:
                pass
        if self._session is not None and not self._session.closed:
            try:
                await self._session.close()
            except Exception:
                pass
        self._connected = False
        logger.info("WebSocket notifier stopped for user %d", self.user_id)

    async def _connect_and_run(self) -> None:
        """Подключиться к WebSocket и обрабатывать сообщения."""
        # 1. Получить connectionToken через negotiate
        token = await self.api.get_notify_id_token()
        if not token:
            raise RuntimeError(f"Failed to negotiate connectionToken for user {self.user_id}")

        # 2. Подключиться к WebSocket
        ws_url = WS_URL + token
        headers = {"Authorization": f"Bearer {self.api.access_token}"}

        # Создаём отдельную сессию для WS (не используем API-сессию, чтобы не мешать)
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=None, sock_read=120)
            self._session = aiohttp.ClientSession(timeout=timeout)

        try:
            async with self._session.ws_connect(
                ws_url, headers=headers, ssl=False, heartbeat=30
            ) as ws:
                self._ws = ws
                self._connected = True
                self._reconnect_delay = 1
                logger.info("WS connected for user %d", self.user_id)

                # 3. Отправить handshake
                await ws.send_str(WS_HANDSHAKE_MESSAGE)

                # 4. Обрабатывать входящие сообщения
                async for msg in ws:
                    if self._stop_event.is_set():
                        break

                    if msg.type == aiohttp.WSMsgType.TEXT:
                        await self._handle_message(msg.data, ws)
                    elif msg.type == aiohttp.WSMsgType.PING:
                        await ws.pong()
                    elif msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                        logger.debug("WS closed/error for user %d: %s", self.user_id, msg.data)
                        break
        finally:
            self._connected = False
            self._ws = None
            logger.info("WS disconnected for user %d", self.user_id)

    async def _handle_message(self, raw: str, ws: aiohttp.ClientWebSocketResponse) -> None:
        """Обработать входящее WebSocket-сообщение."""
        payload = raw.rstrip(WS_MESSAGE_END)

        # Пропустить handshake ack
        if payload == "{}":
            logger.debug("WS handshake ack for user %d", self.user_id)
            return

        try:
            data = json.loads(payload)
        except json.JSONDecodeError:
            logger.debug("Non-JSON WS frame for user %d: %s", self.user_id, payload[:200])
            return

        msg_type = data.get("type")

        # type=1 — invocation (вызов метода)
        if msg_type == 1:
            await self._handle_invocation(data)
        # type=6 — ping (нужно отправить обратно)
        elif msg_type == 6:
            await ws.send_str(payload + WS_MESSAGE_END)
        # type=3 — completion
        elif msg_type == 3:
            logger.debug("WS completion frame for user %d: %s", self.user_id, data)
        else:
            logger.debug("Unknown WS frame type=%s for user %d", msg_type, self.user_id)

    async def _handle_invocation(self, data: dict) -> None:
        """Обработать invocation-сообщение (вызов метода от сервера)."""
        target = data.get("target")
        args = data.get("arguments") or []

        if target == "ReceivePush":
            push_data = args[2] if len(args) >= 3 else None
            if isinstance(push_data, dict):
                event = push_data.get("EventMessage")

                if event == "DomofonCalling":
                    # Звонок в домофон!
                    call_id = push_data.get("CallId")
                    if call_id:
                        push_data["PhotoUrl"] = PHOTO_URL + str(call_id)

                    logger.info(
                        "Incoming call for user %d: DoorId=%s, CallId=%s",
                        self.user_id,
                        push_data.get("DoorId"),
                        call_id,
                    )

                    # Вызвать callback
                    try:
                        await self.on_incoming_call(push_data)
                    except Exception as e:
                        logger.error("Error in on_incoming_call callback for user %d: %s", self.user_id, e)
                else:
                    logger.debug(
                        "Unknown EventMessage=%s for user %d: %s",
                        event, self.user_id, str(push_data)[:200],
                    )

        elif target in ("ReceiveOnline", "ReceiveOffline"):
            user = args[0] if args else "?"
            status = target.replace("ReceiveO", "o")
            logger.debug("User %s is %s (notifier for user %d)", user, status, self.user_id)

        elif target == "ReceiveMessage":
            logger.debug("Chat message received for user %d", self.user_id)

        else:
            logger.debug("Unknown WS target=%s for user %d", target, self.user_id)

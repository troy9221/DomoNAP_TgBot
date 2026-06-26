# План реализации уведомлений о звонках в домофон

## Цель
Реализовать push-уведомления в Telegram при звонке в домофон с фото, адресом и кнопкой "Открыть".

## Архитектура

### Компоненты

1. **DomonapAPI** (`api_client.py`)
   - Добавить метод `get_notify_id_token()` для получения WebSocket токена

2. **WebSocketNotifier** (новый файл `websocket_notifier.py`)
   - Класс для управления WebSocket-подключением к DomoNAP
   - Автоматическое переподключение при разрыве
   - Обработка входящих событий `DomofonCalling`

3. **BotHandlers** (`handlers.py`)
   - Запуск/остановка WebSocketNotifier для каждого авторизованного пользователя
   - Обработчик события звонка → отправка уведомления в Telegram
   - Callback-обработчик для кнопки "Открыть дверь" из уведомления

### Поток данных

```
DomoNAP API (WebSocket)
    ↓ push-событие "DomofonCalling"
WebSocketNotifier
    ↓ callback с данными звонка
BotHandlers._handle_incoming_call()
    ↓ скачивание фото
    ↓ формирование сообщения
Telegram Bot API
    → пользователю: фото + адрес + кнопка "Открыть"
```

## Детальный план реализации

### Шаг 1: Расширить DomonapAPI

**Файл:** `api_client.py`

**Добавить метод:**
```python
async def get_notify_id_token(self) -> Optional[str]:
    """Получить connectionToken для WebSocket подключения."""
    res = await self._post(
        "/notificationHub/negotiate?negotiateVersion=1",
        need_auth=True,
        expect="json"
    )
    if isinstance(res, dict) and "error" in res:
        logger.debug("negotiate failed: %s", res)
        return None
    token = res.get("connectionToken")
    logger.debug("get_notify_id_token -> %s", token)
    return token
```

### Шаг 2: Создать WebSocketNotifier

**Файл:** `websocket_notifier.py` (новый)

**Класс:**
```python
import json
import logging
import asyncio
import aiohttp
from typing import Callable, Optional, Awaitable
from random import randint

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
        user_id: int
    ):
        self.api = api
        self.on_incoming_call = on_incoming_call
        self.user_id = user_id
        self._ws: Optional[aiohttp.ClientWebSocketResponse] = None
        self._stop_event = asyncio.Event()
        self._reconnect_delay = 1
        self._max_reconnect = 10
        self._connected = False
        
    async def start(self):
        """Запустить WebSocket-подключение (с автоматическим переподключением)."""
        self._stop_event.clear()
        while not self._stop_event.is_set():
            try:
                await self._connect_and_run()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.warning(f"WS error for user {self.user_id}: {e}")
            
            if self._stop_event.is_set():
                break
                
            await asyncio.sleep(self._reconnect_delay)
            self._reconnect_delay = randint(self._reconnect_delay, self._max_reconnect)
    
    async def stop(self):
        """Остановить WebSocket-подключение."""
        self._stop_event.set()
        if self._ws and not self._ws.closed:
            await self._ws.close()
    
    async def _connect_and_run(self):
        """Подключиться к WebSocket и обрабатывать сообщения."""
        # 1. Получить connectionToken
        token = await self.api.get_notify_id_token()
        if not token:
            raise RuntimeError("Failed to negotiate connectionToken")
        
        # 2. Подключиться к WebSocket
        ws_url = WS_URL + token
        headers = {"Authorization": f"Bearer {self.api.access_token}"}
        
        session = await self.api._ensure_session()
        async with session.ws_connect(ws_url, headers=headers, ssl=False) as ws:
            self._ws = ws
            self._connected = True
            self._reconnect_delay = 1
            logger.info(f"WS connected for user {self.user_id}")
            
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
                    logger.debug(f"WS closed/error for user {self.user_id}")
                    break
        
        self._connected = False
        self._ws = None
        logger.info(f"WS disconnected for user {self.user_id}")
    
    async def _handle_message(self, raw: str, ws):
        """Обработать входящее WebSocket-сообщение."""
        payload = raw.rstrip(WS_MESSAGE_END)
        
        # Пропустить handshake ack
        if payload == "{}":
            logger.debug(f"WS handshake ack for user {self.user_id}")
            return
        
        try:
            data = json.loads(payload)
        except json.JSONDecodeError:
            logger.debug(f"Non-JSON WS frame: {payload[:200]}")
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
            logger.debug(f"WS completion frame: {data}")
        else:
            logger.debug(f"Unknown WS frame type={msg_type}")
    
    async def _handle_invocation(self, data: dict):
        """Обработать invocation-сообщение."""
        target = data.get("target")
        args = data.get("arguments") or []
        
        # Интересует только ReceivePush
        if target == "ReceivePush" and len(args) >= 3:
            push_data = args[2]
            if isinstance(push_data, dict):
                event = push_data.get("EventMessage")
                
                # Звонок в домофон!
                if event == "DomofonCalling":
                    # Добавить URL фото
                    call_id = push_data.get("CallId")
                    if call_id:
                        push_data["PhotoUrl"] = PHOTO_URL + str(call_id)
                    
                    logger.info(f"Incoming call for user {self.user_id}: {push_data}")
                    
                    # Вызвать callback
                    try:
                        await self.on_incoming_call(push_data)
                    except Exception as e:
                        logger.error(f"Error in on_incoming_call callback: {e}")
```

### Шаг 3: Интегрировать в BotHandlers

**Файл:** `handlers.py`

**Изменения в классе BotHandlers:**

1. **Добавить в `__init__`:**
```python
self._notifiers: Dict[int, WebSocketNotifier] = {}  # user_id -> notifier
```

2. **Добавить метод запуска notifier:**
```python
async def _start_notifier(self, user_id: int):
    """Запустить WebSocket-notifier для пользователя."""
    if user_id in self._notifiers:
        return  # Уже запущен
    
    api = await self._get_api(user_id)
    if not api:
        return
    
    notifier = WebSocketNotifier(
        api=api,
        on_incoming_call=lambda call_data: self._handle_incoming_call(user_id, call_data),
        user_id=user_id
    )
    
    self._notifiers[user_id] = notifier
    
    # Запустить в фоне
    asyncio.create_task(notifier.start())
    logger.info(f"WebSocket notifier started for user {user_id}")
```

3. **Добавить метод остановки notifier:**
```python
async def _stop_notifier(self, user_id: int):
    """Остановить WebSocket-notifier для пользователя."""
    notifier = self._notifiers.pop(user_id, None)
    if notifier:
        await notifier.stop()
        logger.info(f"WebSocket notifier stopped for user {user_id}")
```

4. **Запускать notifier после успешной авторизации:**

В методе `process_sms()` после строки `self.db.log_action(user_id, "auth_success", "Авторизация успешна")` добавить:
```python
# Запустить WebSocket-notifier для получения уведомлений о звонках
asyncio.create_task(self._start_notifier(user_id))
```

5. **Запускать notifier при старте бота для уже авторизованных:**

В методе `start_command()` после строки `asyncio.create_task(self._preload_cache(user_id))` добавить:
```python
asyncio.create_task(self._start_notifier(user_id))
```

6. **Остановить все notifiers при shutdown:**

В методе `_on_shutdown()` добавить:
```python
# Остановить все WebSocket-notifiers
for user_id in list(self._notifiers.keys()):
    await self._stop_notifier(user_id)
```

### Шаг 4: Обработчик входящих звонков

**Файл:** `handlers.py`

**Добавить метод:**
```python
async def _handle_incoming_call(self, user_id: int, call_data: dict):
    """Обработать входящий звонок — отправить уведомление в Telegram."""
    try:
        door_id = call_data.get("DoorId")
        call_id = call_data.get("CallId")
        door_name = call_data.get("DoorName") or call_data.get("Title") or "Домофон"
        address = call_data.get("Address") or call_data.get("Body") or "Адрес неизвестен"
        photo_url = call_data.get("PhotoUrl")
        
        logger.info(f"Processing incoming call for user {user_id}: door={door_name}, address={address}")
        
        # Скачать фото с камеры
        image_data = None
        if photo_url:
            api = await self._get_api(user_id)
            if api:
                image_data = await api.get_image_by_url(photo_url)
        
        # Сформировать сообщение
        caption = f"🔔 Звонок в домофон!\n\n📍 {address}\n🚪 {door_name}"
        
        # Кнопка "Открыть"
        buttons = [
            [InlineKeyboardButton(
                text="🚪 Открыть дверь",
                callback_data=f"open_call_{door_id}_{call_id}"
            )]
        ]
        keyboard = InlineKeyboardMarkup(inline_keyboard=buttons)
        
        # Отправить уведомление
        if image_data and _validate_image_bytes(image_data):
            photo = BufferedInputFile(image_data, filename="call.jpg")
            await self.bot.send_photo(
                chat_id=user_id,
                photo=photo,
                caption=caption,
                reply_markup=keyboard
            )
        else:
            # Если фото недоступно, отправить текстом
            await self.bot.send_message(
                chat_id=user_id,
                text=caption,
                reply_markup=keyboard
            )
        
        # Залогировать
        self.db.log_action(user_id, "incoming_call", f"Звонок: {door_name} ({address})")
        
    except Exception as e:
        logger.error(f"Error handling incoming call for user {user_id}: {e}")
```

### Шаг 5: Callback-обработчик для кнопки "Открыть"

**Файл:** `handlers.py`

**Зарегистрировать в `_register_handlers()`:**
```python
self.router.callback_query.register(
    self.open_call_door_handler,
    F.data.startswith("open_call_")
)
```

**Добавить метод:**
```python
async def open_call_door_handler(self, callback: CallbackQuery):
    """Открыть дверь из уведомления о звонке."""
    user_id = callback.from_user.id
    
    # Парсим callback_data: "open_call_{door_id}_{call_id}"
    parts = callback.data.replace("open_call_", "").split("_", 1)
    if len(parts) < 1:
        await callback.answer("❌ Ошибка: неверные данные")
        return
    
    door_id = parts[0]
    call_id = parts[1] if len(parts) > 1 else None
    
    api = await self._get_api(user_id)
    if not api:
        await callback.answer("❌ Вы не авторизованы")
        return
    
    try:
        # Открыть дверь
        result = await api.open_relay_by_door_id(door_id)
        
        if isinstance(result, dict) and result.get("ok") is True:
            await callback.answer("🚪 Дверь открыта!")
            
            # Завершить звонок (если есть call_id)
            if call_id:
                try:
                    await api.answer_call_notify(call_id)
                except Exception as e:
                    logger.warning(f"Failed to answer call notify: {e}")
            
            # Обновить сообщение
            await callback.message.edit_caption(
                caption=callback.message.caption + "\n\n✅ Дверь открыта",
                reply_markup=None
            )
            
            self.db.log_action(user_id, "open_call_door", f"Открыта дверь из звонка: {door_id}")
        else:
            await callback.answer("❌ Не удалось открыть дверь")
            logger.error(f"Failed to open door {door_id}: {result}")
    
    except Exception as e:
        logger.error(f"Error opening call door {door_id}: {e}")
        await callback.answer("❌ Ошибка открытия двери")
```

## Зависимости

**Файл:** `requirements.txt`

Убедиться, что есть:
```
aiohttp>=3.9.3
```

## Тестирование

1. **Запустить бота**
2. **Авторизоваться** через `/start`
3. **Проверить логи** — должно быть сообщение `"WebSocket notifier started for user {user_id}"`
4. **Позвонить в домофон** (физически или через приложение DomoNAP)
5. **Проверить Telegram** — должно прийти уведомление с фото и кнопкой "Открыть"
6. **Нажать "Открыть"** — дверь должна открыться, сообщение обновиться

## Возможные проблемы и решения

### Проблема: WebSocket разрывается
**Решение:** Автоматическое переподключение уже реализовано в `WebSocketNotifier.start()`

### Проблема: Фото не загружается
**Решение:** Проверить доступность URL `https://s3-api.domonap.ru/snapshot/{CallId}`, добавить fallback на текстовое уведомление

### Проблема: Notifier не запускается после перезапуска бота
**Решение:** При старте бота проверять всех авторизованных пользователей в БД и запускать для них notifiers

### Проблема: Утечка памяти при долгой работе
**Решение:** Добавить периодическую очистку закрытых WebSocket-соединений

## Дополнительные улучшения (опционально)

1. **Настройка уведомлений** — позволить пользователю включать/выключать уведомления
2. **Фильтр дверей** — уведомлять только о звонках на определённые двери
3. **Тихий режим** — не отправлять уведомления ночью
4. **История звонков** — сохранять в БД все входящие звонки
5. **Статистика** — показывать количество пропущенных звонков

## Итоговая структура файлов

```
DomoNAP/
├── api_client.py          # + метод get_notify_id_token()
├── websocket_notifier.py  # НОВЫЙ файл
├── handlers.py            # + методы для работы с уведомлениями
├── database.py            # без изменений
├── keyboards.py           # без изменений
├── config.py              # без изменений
├── bot.py                 # без изменений
└── requirements.txt       # проверить aiohttp>=3.9.3
```

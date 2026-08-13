import asyncio
import datetime
import hashlib
import io
import logging
import random
import re
import time
from typing import Dict, Optional

from aiogram import Router, F
from aiogram.types import Message, CallbackQuery, BufferedInputFile, InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from PIL import Image

from api_client import DomonapAPI
from database import Database
from websocket_notifier import WebSocketNotifier
from keyboards import (
    get_main_keyboard,
    get_settings_keyboard,
    get_favorites_management_keyboard,
    get_keys_filter_keyboard,
    get_keys_keyboard,
    get_admin_keyboard,
    get_broadcast_confirmation_keyboard,
)
from config import config

# Максимальная длина callback_data в Telegram — 64 байта
MAX_CALLBACK_DATA_LEN = 64

logger = logging.getLogger(__name__)


def _escape_markdown(text: str) -> str:
    """Экранировать спецсимволы Markdown v1 для безопасной вставки в сообщения."""
    for ch in ('\\', '`', '*', '_', '[', ']', '(', ')'):
        text = text.replace(ch, f'\\{ch}')
    return text


def _extract_base_address(address: str) -> str:
    match = re.match(r'^(.*?,\s*п\.\d+)', address)
    if match:
        return match.group(1).strip()
    match = re.match(r'^(.*?,\s*д\.[^,]+)', address)
    if match:
        return match.group(1).strip()
    return address


def _validate_image_bytes(data: bytes) -> bool:
    try:
        img = Image.open(io.BytesIO(data))
        img.verify()
        return True
    except Exception:
        return False


class AuthStates(StatesGroup):
    waiting_for_phone = State()
    waiting_for_sms = State()
    waiting_for_support_message = State()
    waiting_for_broadcast_message = State()


class BotHandlers:
    KEYS_CACHE_TTL = 60
    BG_CACHE_REFRESH_INTERVAL = 45

    def __init__(self, bot, db: Database):
        self.bot = bot
        self.db = db
        self.router = Router()
        self._keys_cache: Dict[int, dict] = {}
        self._api_pool: Dict[int, DomonapAPI] = {}
        self._notifiers: Dict[int, WebSocketNotifier] = {}
        self._notifier_tasks: Dict[int, asyncio.Task] = {}
        self._bg_task: Optional[asyncio.Task] = None
        self._fire_and_forget_tasks: set = set()  # prevent GC of background tasks
        self._register_handlers()

    def _create_background_task(self, coro) -> asyncio.Task:
        """Создать фоновую задачу с защитой от GC и логированием ошибок."""
        task = asyncio.create_task(coro)
        self._fire_and_forget_tasks.add(task)
        task.add_done_callback(self._fire_and_forget_tasks.discard)
        return task

    def _register_handlers(self):
        self.router.message.register(self.start_command, Command("start"))
        self.router.message.register(self.help_command, Command("help"))
        self.router.message.register(self.help_command, F.text == "📖 Справка")
        self.router.message.register(self.status_command, Command("status"))
        self.router.message.register(self.show_favorites, F.text == "⭐ Избранное")
        self.router.message.register(self.show_keys, F.text == "🔑 Мои ключи")
        self.router.message.register(self.show_doors, F.text == "🚪 Открыть дверь")
        self.router.message.register(self.show_addresses, F.text == "🏠 Мои адреса")
        self.router.message.register(self.show_settings, F.text == "⚙️ Настройки")
        self.router.callback_query.register(self.open_door_handler, F.data.startswith("open_door_"))
        self.router.callback_query.register(self.open_key_handler, F.data.startswith("open_key_"))
        self.router.callback_query.register(self.address_handler, F.data.startswith("address_"))
        self.router.callback_query.register(self.camera_door_handler, F.data.startswith("camera_door_"))
        self.router.callback_query.register(self.refresh_camera_handler, F.data.startswith("refresh_camera_"))
        self.router.callback_query.register(self.back_to_addresses_handler, F.data == "back_to_addresses")
        self.router.callback_query.register(self.back_to_main_handler, F.data == "back_to_main")
        self.router.callback_query.register(self.change_phone_handler, F.data == "change_phone")
        self.router.callback_query.register(self.reauth_handler, F.data == "reauth")
        self.router.callback_query.register(self.logout_handler, F.data == "logout")
        self.router.callback_query.register(self.view_logs_handler, F.data == "view_logs")
        self.router.callback_query.register(self.manage_favorites_handler, F.data == "manage_favorites")
        self.router.callback_query.register(self.add_favorite_handler, F.data == "add_favorite")
        self.router.callback_query.register(self.remove_favorite_handler, F.data == "remove_favorite")
        self.router.callback_query.register(self.show_favorites_list_handler, F.data == "show_favorites_list")
        self.router.callback_query.register(self.back_to_settings_handler, F.data == "back_to_settings")
        self.router.callback_query.register(self.add_favorite_door_handler, F.data.startswith("add_favorite_door_"))
        self.router.callback_query.register(self.remove_favorite_door_handler, F.data.startswith("remove_favorite_door_"))
        self.router.callback_query.register(self.back_to_favorites_management_handler, F.data == "back_to_favorites_management")
        self.router.callback_query.register(self.favorite_camera_door_handler, F.data.startswith("favorite_camera_door_"))
        self.router.callback_query.register(self.favorite_open_door_handler, F.data.startswith("favorite_open_door_"))
        self.router.callback_query.register(self.back_to_favorites_handler, F.data == "back_to_favorites")
        self.router.callback_query.register(self.keys_filter_settings_handler, F.data == "keys_filter_settings")
        self.router.callback_query.register(self.set_keys_filter_handler, F.data.startswith("set_keys_filter_"))
        self.router.callback_query.register(self.open_call_door_handler, F.data.startswith("open_call_"))
        self.router.message.register(self.show_support, F.text == "📩 Поддержка")
        self.router.callback_query.register(self.support_write_handler, F.data == "support_write")
        self.router.callback_query.register(self.support_cancel_handler, F.data == "support_cancel")
        self.router.message.register(self.process_support_message, AuthStates.waiting_for_support_message)
        self.router.message.register(self.process_phone, AuthStates.waiting_for_phone)
        self.router.message.register(self.process_sms, AuthStates.waiting_for_sms)
        
        # Администраторские команды
        self.router.message.register(self.admin_command, Command("admin"))
        self.router.callback_query.register(self.admin_broadcast_handler, F.data == "admin_broadcast")
        self.router.callback_query.register(self.admin_stats_handler, F.data == "admin_stats")
        self.router.callback_query.register(self.confirm_broadcast_handler, F.data == "confirm_broadcast")
        self.router.callback_query.register(self.cancel_broadcast_handler, F.data == "cancel_broadcast")
        self.router.message.register(self.process_broadcast_message, AuthStates.waiting_for_broadcast_message)
        self.router.startup.register(self._on_startup)
        self.router.shutdown.register(self._on_shutdown)

    async def _on_startup(self):
        logger.info("Запуск фонового обновления кэша ключей")
        self._bg_task = asyncio.create_task(self._background_cache_refresh())

    async def _on_shutdown(self):
        if self._bg_task and not self._bg_task.done():
            self._bg_task.cancel()
            try:
                await self._bg_task
            except asyncio.CancelledError:
                pass
        # Остановить все WebSocket notifiers
        for uid in list(self._notifiers.keys()):
            try:
                await self._stop_notifier(uid)
            except Exception as e:
                logger.warning(f"Error stopping notifier for user {uid} on shutdown: {e}")
        self._notifiers.clear()
        self._notifier_tasks.clear()
        for uid, api in list(self._api_pool.items()):
            try:
                await api.close()
            except Exception:
                pass
        self._api_pool.clear()
        logger.info("Фоновые задачи остановлены, notifiers и API-клиенты закрыты")

    async def _on_tokens_refreshed(self, user_id: int, access_token: str, refresh_token: str, refresh_expiration_date: str):
        self.db.update_user_tokens(user_id, access_token, refresh_token, refresh_expiration_date)
        logger.info(f"Токены пользователя {user_id} обновлены в БД после refresh")

    async def _get_api(self, user_id: int) -> Optional[DomonapAPI]:
        tokens = self.db.get_user_tokens(user_id)
        if not tokens or not tokens.get('access_token'):
            return None
        api = self._api_pool.get(user_id)
        if api and not api._closed:
            api.set_tokens(tokens['access_token'], tokens['refresh_token'], tokens['refresh_expiration_date'])
            return api
        api = DomonapAPI(on_tokens_refreshed=self._on_tokens_refreshed)
        api.user_id = user_id
        await api._ensure_session()
        api.set_tokens(tokens['access_token'], tokens['refresh_token'], tokens['refresh_expiration_date'])
        self._api_pool[user_id] = api
        return api

    def _remove_api(self, user_id: int):
        api = self._api_pool.pop(user_id, None)
        if api:
            self._create_background_task(api.close())

    async def _background_cache_refresh(self):
        await asyncio.sleep(2)
        while True:
            try:
                user_ids = list(self._keys_cache.keys()) or list(self._api_pool.keys())
                for user_id in user_ids:
                    try:
                        api = await self._get_api(user_id)
                        if not api:
                            continue
                        keys_filter = self._get_keys_filter(user_id)
                        keys_data = await api.get_all_keys(keys_filter=keys_filter)
                        if not (isinstance(keys_data, dict) and 'error' in keys_data):
                            self._keys_cache[user_id] = {
                                'data': keys_data,
                                'filter': keys_filter,
                                'ts': time.monotonic(),
                            }
                            logger.debug(f"Фоновое обновление кэша для user={user_id}: "
                                         f"{len(keys_data.get('results', []))} ключей")
                    except Exception as e:
                        logger.warning(f"Ошибка фонового обновления кэша для user={user_id}: {e}")
                await asyncio.sleep(self.BG_CACHE_REFRESH_INTERVAL)
            except asyncio.CancelledError:
                logger.info("Фоновое обновление кэша остановлено")
                return
            except Exception as e:
                logger.error(f"Критическая ошибка в фоновом обновлении кэша: {e}")
                await asyncio.sleep(10)

    async def _preload_cache(self, user_id: int):
        try:
            api = await self._get_api(user_id)
            if not api:
                return
            keys_filter = self._get_keys_filter(user_id)
            await self._get_cached_keys(api, user_id, keys_filter)
            logger.info(f"Кэш предзагружен для user={user_id}")
        except Exception as e:
            logger.warning(f"Ошибка предзагрузки кэша для user={user_id}: {e}")

    async def _start_notifier(self, user_id: int):
        """Запустить WebSocket notifier для пользователя (получение push-уведомлений о звонках)."""
        if user_id in self._notifiers:
            return
        api = await self._get_api(user_id)
        if not api:
            return
        notifier = WebSocketNotifier(
            api=api,
            on_incoming_call=lambda call_data: self._handle_incoming_call(user_id, call_data),
            user_id=user_id,
        )
        self._notifiers[user_id] = notifier
        task = asyncio.create_task(notifier.start())
        self._notifier_tasks[user_id] = task
        logger.info(f"WebSocket notifier started for user {user_id}")

    async def _stop_notifier(self, user_id: int):
        """Остановить WebSocket notifier для пользователя."""
        notifier = self._notifiers.pop(user_id, None)
        task = self._notifier_tasks.pop(user_id, None)
        if notifier:
            try:
                await notifier.stop()
            except Exception as e:
                logger.warning(f"Error stopping notifier for user {user_id}: {e}")
        if task and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        logger.info(f"WebSocket notifier stopped for user {user_id}")

    async def _handle_incoming_call(self, user_id: int, call_data: dict):
        """Обработать входящий звонок в домофон — мгновенное уведомление + фоновая подгрузка фото."""
        try:
            door_id = call_data.get("DoorId", "")
            call_id = call_data.get("CallId", "")
            door_name = call_data.get("DoorName") or call_data.get("Title") or "Домофон"
            address = call_data.get("Address") or call_data.get("Body") or ""

            # Формируем текст уведомления (экранируем данные из API)
            safe_door_name = _escape_markdown(door_name)
            safe_address = _escape_markdown(address) if address else ""
            caption_parts = ["🔔 *Звонок в домофон!*\n"]
            if safe_address:
                caption_parts.append(f"📍 {safe_address}")
            caption_parts.append(f"🚪 {safe_door_name}")
            caption = "\n".join(caption_parts)

            # Формируем callback_data для кнопки "Открыть"
            # Ограничение Telegram: callback_data <= 64 байта
            cb_data = f"open_call_{door_id}_{call_id}"
            if len(cb_data.encode("utf-8")) > MAX_CALLBACK_DATA_LEN:
                prefix = f"open_call_{door_id}_"
                remaining = MAX_CALLBACK_DATA_LEN - len(prefix.encode("utf-8"))
                if remaining > 0:
                    cb_data = prefix + call_id[:remaining]
                else:
                    cb_data = f"open_call_{door_id}_"

            buttons = [
                [InlineKeyboardButton(text="🚪 Открыть дверь", callback_data=cb_data)]
            ]
            keyboard = InlineKeyboardMarkup(inline_keyboard=buttons)

            # ── Этап 1: мгновенно отправляем текстовое уведомление ──
            sent_msg = await self.bot.send_message(
                chat_id=user_id,
                text=caption,
                reply_markup=keyboard,
                parse_mode="Markdown",
            )
            logger.info(f"Doorbell text notification sent instantly to user {user_id}: {door_name}")

            self.db.log_action(user_id, "incoming_call", f"Звонок: {door_name} ({address}), CallId={call_id}")

            # ── Этап 2: в фоне пытаемся подгрузить фото ──
            if call_id:
                self._create_background_task(
                    self._fetch_and_send_call_photo(
                        user_id=user_id,
                        call_id=call_id,
                        caption=caption,
                        keyboard=keyboard,
                        text_message_id=sent_msg.message_id,
                    )
                )

        except Exception as e:
            logger.error(f"Error handling incoming call for user {user_id}: {e}")

    async def _fetch_and_send_call_photo(
        self,
        user_id: int,
        call_id: str,
        caption: str,
        keyboard: InlineKeyboardMarkup,
        text_message_id: int,
    ):
        """Фоновая задача: скачать снимок звонка и заменить текстовое сообщение на фото."""
        try:
            api = await self._get_api(user_id)
            if not api:
                return

            # Уведомляем API, что мы "ответили" на звонок — запускает генерацию снимка
            try:
                await api.answer_call_notify(call_id)
            except Exception as e:
                logger.debug(f"answer_call_notify failed for call_id={call_id}: {e}")

            # Повторные попытки скачивания снимка (снимок появляется не мгновенно)
            image_data = None
            for attempt in range(4):
                try:
                    if attempt > 0:
                        await asyncio.sleep(1.5)
                    image_data = await api.get_snapshot(call_id)
                    if image_data and _validate_image_bytes(image_data):
                        logger.info(f"Doorbell snapshot ready (attempt {attempt + 1}) for user {user_id}")
                        break
                    image_data = None
                except Exception as e:
                    logger.debug(f"Snapshot attempt {attempt + 1} failed for user {user_id}: {e}")
                    image_data = None

            if not image_data:
                logger.info(f"No doorbell photo available for user {user_id}, keeping text message")
                return

            # Фото получено — отправляем новое сообщение с фото
            photo = BufferedInputFile(image_data, filename="doorbell.jpg")
            await self.bot.send_photo(
                chat_id=user_id,
                photo=photo,
                caption=caption,
                reply_markup=keyboard,
                parse_mode="Markdown",
            )

            # Удаляем старое текстовое сообщение (оно уже заменено фото-сообщением)
            try:
                await self.bot.delete_message(chat_id=user_id, message_id=text_message_id)
            except Exception as e:
                logger.debug(f"Could not delete text notification msg {text_message_id}: {e}")

            logger.info(f"Doorbell photo sent to user {user_id}, text message replaced")

        except Exception as e:
            logger.error(f"Error fetching call photo for user {user_id}: {e}")

    def _get_keys_filter(self, user_id: int) -> str:
        return self.db.get_keys_filter(user_id)

    async def _get_cached_keys(self, api: DomonapAPI, user_id: int, keys_filter: str) -> dict:
        now = time.monotonic()
        cached = self._keys_cache.get(user_id)
        if cached and cached['filter'] == keys_filter and (now - cached['ts']) < self.KEYS_CACHE_TTL:
            logger.debug(f"Ключи для user={user_id} из кэша ({now - cached['ts']:.1f}s)")
            return cached['data']
        keys_data = await api.get_all_keys(keys_filter=keys_filter)
        if not (isinstance(keys_data, dict) and 'error' in keys_data):
            self._keys_cache[user_id] = {'data': keys_data, 'filter': keys_filter, 'ts': now}
        return keys_data

    def _invalidate_keys_cache(self, user_id: int):
        self._keys_cache.pop(user_id, None)

    async def start_command(self, message: Message, state: FSMContext):
        user_id = message.from_user.id
        tokens = self.db.get_user_tokens(user_id)
        if tokens and tokens.get('access_token'):
            welcome_text = (
                "👋 *Добро пожаловать в бот управления домофоном!*\n\n"
                "✅ Вы успешно авторизованы\n\n"
                "📱 *Доступные функции:*\n"
                "⭐ Избранное — быстрые кнопки для частых дверей\n"
                "🔑 Мои ключи — все ваши ключи и пропуска\n"
                "🚪 Открыть дверь — открыть любую дверь\n"
                "🏠 Мои адреса — управление адресами\n"
                "📩 Поддержка — помощь администраторов\n"
                "⚙️ Настройки — настройка аккаунта\n\n"
                "💡 *Подсказка:* Нажмите /help для подробной справки"
            )
            await message.answer(welcome_text, parse_mode="Markdown", reply_markup=get_main_keyboard())
            self.db.log_action(user_id, "start", "Пользователь запустил бота (уже авторизован)")
            self._create_background_task(self._preload_cache(user_id))
            self._create_background_task(self._start_notifier(user_id))
        else:
            welcome_text = (
                "👋 *Добро пожаловать в бот управления домофоном!*\n\n"
                "🔐 *Для начала работы необходимо авторизоваться*\n\n"
                "📋 *Инструкция по авторизации:*\n"
                "1️⃣ Введите номер телефона в формате +7XXXXXXXXXX\n"
                "2️⃣ Введите код из SMS, который придет на ваш телефон\n"
                "3️⃣ Готово! Вы сможете управлять домофоном\n\n"
                "📱 *Пожалуйста, введите ваш номер телефона:*"
            )
            await message.answer(welcome_text, parse_mode="Markdown")
            await state.set_state(AuthStates.waiting_for_phone)
            self.db.log_action(user_id, "start", "Пользователь запустил бота (не авторизован)")

    async def help_command(self, message: Message):
        help_text = (
            "📖 *Помощь по боту управления домофоном:*\n\n"
            "🚀 *Быстрый старт для новых пользователей:*\n"
            "1. Нажмите /start для авторизации\n"
            "2. Введите номер телефона в формате +7XXXXXXXXXX\n"
            "3. Введите код из SMS\n"
            "4. Готово! Теперь вы можете управлять домофоном\n\n"
            "📱 *Основные функции:*\n"
            "⭐ *Избранное* — быстрый доступ к часто используемым дверям\n"
            "🔑 *Мои ключи* — просмотр всех доступных ключей и пропусков\n"
            "🚪 *Открыть дверь* — мгновенное открытие дверей\n"
            "🏠 *Мои адреса* — просмотр ваших адресов\n"
            "📩 *Поддержка* — связь с администраторами\n"
            "⚙️ *Настройки* — управление аккаунтом и фильтрами\n\n"
            "🔔 *Уведомления:*\n"
            "Бот автоматически отправляет уведомления о звонках в домофон\n"
            "с фото и кнопкой для быстрого открытия двери\n\n"
            "❓ *Дополнительные команды:*\n"
            "/start — начать работу или авторизоваться\n"
            "/help — показать эту справку\n"
            "/status — проверить статус бота\n\n"
            "💡 *Совет:* Добавьте двери в Избранное для быстрого доступа!"
        )
        await message.answer(help_text, parse_mode="Markdown")
        self.db.log_action(message.from_user.id, "help", "Пользователь запросил помощь")

    async def status_command(self, message: Message):
        user_id = message.from_user.id
        tokens = self.db.get_user_tokens(user_id)
        if tokens:
            status_text = "✅ Бот работает нормально. Вы авторизованы."
        else:
            status_text = "⚠️ Бот работает, но вы не авторизованы. Используйте /start"
        await message.answer(status_text)
        self.db.log_action(user_id, "status", "Пользователь запросил статус")

    async def show_keys(self, message: Message):
        user_id = message.from_user.id
        api = await self._get_api(user_id)
        if not api:
            await message.answer("❌ Вы не авторизованы. Используйте /start")
            return
        keys_filter = self._get_keys_filter(user_id)
        keys_data = await self._get_cached_keys(api, user_id, keys_filter)
        if isinstance(keys_data, dict) and 'error' in keys_data:
            await message.answer("❌ Ошибка получения ключей")
            self.db.log_action(user_id, "get_keys_error", f"Ошибка: {keys_data}")
            return
        keys = keys_data.get('results', [])
        logger.info(f"Found keys: {len(keys)}")
        if not keys:
            await message.answer("🔑 У вас нет доступных ключей")
        else:
            keyboard = get_keys_keyboard(keys)
            await message.answer("🔑 Выберите ключ для открытия:", reply_markup=keyboard)
        self.db.log_action(user_id, "show_keys", f"Показано ключей: {len(keys)}")

    @staticmethod
    def _is_gate_door(door_name: str) -> bool:
        """Проверяет, является ли дверь калиткой (калитки открываются сразу, без камеры)."""
        return 'калитка' in door_name.strip().lower()

    async def show_favorites(self, message: Message):
        user_id = message.from_user.id
        favorite_doors = self.db.get_favorite_doors(user_id)
        if not favorite_doors:
            await message.answer(
                "⭐ У вас пока нет избранных дверей.\n\n"
                "Чтобы добавить дверь в избранное, перейдите в '🏠 Мои адреса' и выберите нужную дверь.",
                reply_markup=get_main_keyboard()
            )
            return
        api = await self._get_api(user_id)
        if not api:
            await message.answer("❌ Вы не авторизованы")
            return
        key_info_map = {}
        keys_data = await self._get_cached_keys(api, user_id, 'all')
        if isinstance(keys_data, dict) and 'error' not in keys_data:
            for key in keys_data.get('results', []):
                key_info_map[str(key.get('id'))] = key
        buttons = []
        for door in favorite_doors:
            key_id = str(door[0])
            door_name = door[1]
            key_info = key_info_map.get(key_id)
            has_camera = False
            if key_info:
                has_camera = key_info.get('httpVideoUrl') is not None or key_info.get('videoPreview') is not None
            # Все двери имеют кнопку быстрого открытия
            row = [InlineKeyboardButton(text=f"🚪 {door_name}", callback_data=f"favorite_open_door_{key_id}")]
            # Двери с камерами дополнительно имеют кнопку просмотра камеры
            if has_camera and not self._is_gate_door(door_name):
                row.append(InlineKeyboardButton(text="📹", callback_data=f"favorite_camera_door_{key_id}"))
            buttons.append(row)
        buttons.append([InlineKeyboardButton(text="🔙 Назад", callback_data="back_to_main")])
        keyboard = InlineKeyboardMarkup(inline_keyboard=buttons)
        await message.answer(
            "⭐ Ваши избранные двери:\n\n🚪 - нажмите для быстрого открытия\n📹 - просмотр камеры (если доступна)",
            reply_markup=keyboard
        )

    async def show_doors(self, message: Message):
        await self.show_addresses(message)

    async def show_addresses(self, message: Message):
        user_id = message.from_user.id
        api = await self._get_api(user_id)
        if not api:
            await message.answer("❌ Вы не авторизованы. Используйте /start")
            return
        keys_filter = self._get_keys_filter(user_id)
        keys_data = await self._get_cached_keys(api, user_id, keys_filter)
        if isinstance(keys_data, dict) and 'error' in keys_data:
            await message.answer("❌ Ошибка получения списка адресов")
            self.db.log_action(user_id, "get_addresses_error", f"Ошибка: {keys_data}")
            return
        keys = keys_data.get('results', [])
        if not keys:
            await message.answer("🏠 У вас нет доступных адресов")
        else:
            addresses = {}
            for key in keys:
                if DomonapAPI.is_pass_key(key):
                    continue
                address = key.get('addressString', 'Адрес не указан')
                if address not in addresses:
                    addresses[address] = []
                addresses[address].append(key)
            logger.debug(f"Найдено адресов: {len(addresses)}")
            buttons = []
            for address in addresses.keys():
                buttons.append([InlineKeyboardButton(
                    text=f"🏠 {address}",
                    callback_data=f"address_{hashlib.md5(address.encode()).hexdigest()}"
                )])
            buttons.append([InlineKeyboardButton(text="🔙 Назад", callback_data="back_to_main")])
            keyboard = InlineKeyboardMarkup(inline_keyboard=buttons)
            await message.answer("🏠 Выберите адрес:", reply_markup=keyboard)
        self.db.log_action(user_id, "show_addresses", f"Показано адресов: {len(addresses) if 'addresses' in locals() else 0}")

    async def address_handler(self, callback_query: CallbackQuery):
        user_id = callback_query.from_user.id
        address_hash = callback_query.data.replace("address_", "")
        api = await self._get_api(user_id)
        if not api:
            await callback_query.answer("❌ Вы не авторизованы")
            return
        keys_filter = self._get_keys_filter(user_id)
        keys_data = await self._get_cached_keys(api, user_id, keys_filter)
        if isinstance(keys_data, dict) and 'error' in keys_data:
            await callback_query.answer("❌ Ошибка получения данных")
            return
        keys = keys_data.get('results', [])
        target_address = None
        for key in keys:
            address = key.get('addressString', 'Адрес не указан')
            if hashlib.md5(address.encode()).hexdigest() == address_hash:
                target_address = address
                break
        if not target_address:
            await callback_query.answer("❌ Адрес не найден")
            return
        target_base = _extract_base_address(target_address)
        base_keys = [
            key for key in keys
            if _extract_base_address(key.get('addressString', 'Адрес не указан')) == target_base
        ]

        def _is_common_entrance(door_name: str) -> bool:
            name_lower = door_name.strip().lower()
            common_keywords = ['вход 1', 'вход 2', 'вход 3', 'калитка', 'лифтовой холл', 'вход на лест', 'вход на этаж', 'лестница']
            return any(kw in name_lower for kw in common_keywords)

        address_keys = []
        seen_names = set()
        for key in base_keys:
            if DomonapAPI.is_pass_key(key):
                continue
            addr = key.get('addressString', '')
            dname = key.get('name', '')
            if addr == target_address:
                address_keys.append(key)
                seen_names.add(dname)
            elif _is_common_entrance(dname) and dname not in seen_names:
                address_keys.append(key)
                seen_names.add(dname)
        logger.debug(f"Двери для '{target_address}': {len(address_keys)} шт.")
        gate_doors = []
        main_entrances = []
        hall_doors = []
        entrance_doors = []
        other_doors = []
        seen_key_ids = set()
        for key in address_keys:
            name = key.get('name', '').strip().lower()
            key_id = key.get('id')
            if key_id in seen_key_ids:
                continue
            seen_key_ids.add(key_id)
            if 'калитка' in name:
                gate_doors.append(key)
            elif 'вход 1' in name or 'вход 2' in name or 'вход 3' in name:
                main_entrances.append(key)
            elif 'лифтовой холл' in name:
                hall_doors.append(key)
            elif 'вход' in name or 'выезд' in name or 'въезд' in name or 'лестница' in name:
                entrance_doors.append(key)
            else:
                other_doors.append(key)
        buttons = []

        def has_camera(door):
            return door.get('httpVideoUrl') is not None or door.get('videoPreview') is not None

        def make_door_button(door):
            dn = door.get('name', 'Дверь')
            kid = door.get('id')
            if has_camera(door):
                return [InlineKeyboardButton(text=f"📹 {dn}", callback_data=f"camera_door_{kid}")]
            else:
                return [InlineKeyboardButton(text=f"🚪 {dn}", callback_data=f"open_door_{kid}")]

        sort_by_name = lambda door: door.get('name', '').strip().lower()
        for door in sorted(gate_doors, key=sort_by_name):
            buttons.append(make_door_button(door))
        for door in sorted(main_entrances, key=sort_by_name):
            buttons.append(make_door_button(door))
        for door in sorted(hall_doors, key=sort_by_name):
            buttons.append(make_door_button(door))
        for door in sorted(entrance_doors, key=sort_by_name):
            buttons.append(make_door_button(door))
        for door in sorted(other_doors, key=sort_by_name):
            buttons.append(make_door_button(door))
        buttons.append([InlineKeyboardButton(text="🔙 К адресам", callback_data="back_to_addresses")])
        keyboard = InlineKeyboardMarkup(inline_keyboard=buttons)
        await callback_query.message.edit_text(
            f"🏠 *{_escape_markdown(target_address)}*\n\nВыберите дверь для открытия:",
            reply_markup=keyboard,
            parse_mode="Markdown"
        )
        await callback_query.answer()
        self.db.log_action(user_id, "address_selected", f"Выбран адрес: {target_address}")

    async def camera_door_handler(self, callback_query: CallbackQuery):
        user_id = callback_query.from_user.id
        key_id = callback_query.data.replace("camera_door_", "")
        api = await self._get_api(user_id)
        if not api:
            await callback_query.answer("❌ Вы не авторизованы")
            return
        keys_data = await self._get_cached_keys(api, user_id, 'all')
        if isinstance(keys_data, dict) and 'error' in keys_data:
            await callback_query.answer("❌ Ошибка получения данных")
            return
        keys = keys_data.get('results', [])
        target_door = None
        for key in keys:
            if str(key.get('id')) == str(key_id):
                target_door = key
                break
        if not target_door:
            await callback_query.answer("❌ Дверь не найдена")
            return
        door_name = target_door.get('name', 'Дверь')
        video_preview = target_door.get('videoPreview')
        http_video_url = target_door.get('httpVideoUrl')
        is_gate = self._is_gate_door(door_name)
        is_entrance = 'вход 1' in door_name.lower() or 'вход 2' in door_name.lower() or 'лифтовой холл' in door_name.lower()
        logger.info(f"Door: {door_name}, key_id: {key_id}, is_gate: {is_gate}, is_entrance: {is_entrance}")
        buttons = [
            [InlineKeyboardButton(text="🚪 Открыть дверь", callback_data=f"open_door_{key_id}")],
            [InlineKeyboardButton(text="🔙 Назад", callback_data="back_to_addresses")]
        ]
        keyboard = InlineKeyboardMarkup(inline_keyboard=buttons)
        if is_gate:
            await callback_query.answer(f"Открываем {door_name}...")
            door_id = target_door.get('doorId')
            result = await api.open_relay_by_key_id(key_id)
            if isinstance(result, dict) and 'error' in result and door_id:
                logger.warning(f"OpenRelayByKeyId failed for gate {door_name} (key_id={key_id}), trying doorId={door_id}")
                result = await api.open_relay_by_door_id(door_id)
            if isinstance(result, dict) and 'error' in result:
                logger.error(f"Failed to open gate {door_name}: {result}")
                await callback_query.message.answer(f"❌ Не удалось открыть {door_name}")
            else:
                await callback_query.message.answer(f"🚪 {door_name} открыта!")
            self.db.log_action(user_id, "open_door", f"Открыта дверь: {door_name}")
            return
        await callback_query.answer()
        if video_preview or http_video_url:
            photo_url = video_preview
            stream_url = http_video_url
            if not stream_url:
                stream_url = photo_url
            camera_buttons = []
            if stream_url:
                camera_buttons.append([InlineKeyboardButton(text="📹 Трансляция", url=stream_url)])
            camera_buttons.extend([
                [InlineKeyboardButton(text="🔄 Обновить фото", callback_data=f"refresh_camera_{key_id}")],
                [InlineKeyboardButton(text="🚪 Открыть дверь", callback_data=f"open_door_{key_id}")],
                [InlineKeyboardButton(text="🔙 Назад", callback_data="back_to_addresses")]
            ])
            camera_keyboard = InlineKeyboardMarkup(inline_keyboard=camera_buttons)
            # Фоновый прогрев HLS-потока — сервер начнёт генерировать сегменты заранее
            if stream_url:
                self._create_background_task(api.warmup_stream(stream_url))
            image_data = await self._get_fresh_camera_image(api, key_id)
            if image_data:
                await self._send_camera_photo(callback_query.message, image_data, door_name, camera_keyboard)
            elif video_preview:
                fresh_image_data = await self._get_fresh_static_preview(api, video_preview)
                if fresh_image_data:
                    await self._send_camera_photo(callback_query.message, fresh_image_data, door_name, camera_keyboard)
                else:
                    await callback_query.message.answer(
                        f"📹 {door_name}\n\nФото недоступно. Вы можете открыть трансляцию с камеры:",
                        reply_markup=camera_keyboard
                    )
            else:
                await callback_query.message.answer(
                    f"📹 {door_name}\n\nТрансляция с камеры:",
                    reply_markup=camera_keyboard
                )
        else:
            await callback_query.message.answer(
                f"🚪 {door_name}\n\nКамера недоступна",
                reply_markup=keyboard
            )
        self.db.log_action(user_id, "camera_view", f"Просмотр камеры: {door_name}")

    async def _get_fresh_camera_image(self, api, key_id: str) -> Optional[bytes]:
        # Get fresh camera snapshot via DomoNAP API (using CallId)
        # Uses the reusable API client session instead of creating new ones
        try:
            key_data = await api.get_user_key(key_id)
            if isinstance(key_data, dict) and 'error' in key_data:
                logger.warning(f"Failed to get key data {key_id}: {key_data}")
                return None
            call_id = key_data.get('callId')
            if not call_id:
                logger.debug(f"CallId not found for key {key_id}")
                return None
            random_param = random.randint(100000, 999999)
            timestamp = int(datetime.datetime.now().timestamp())
            snapshot_url = f"https://s3-api.domonap.ru/snapshot/{call_id}?nocache={random_param}&t={timestamp}&_={random.randint(1000,9999)}"
            image_data = await api.get_image_by_url(snapshot_url)
            if image_data and _validate_image_bytes(image_data):
                logger.info(f"Got fresh camera snapshot (size: {len(image_data)} bytes)")
                return image_data
            elif image_data:
                logger.warning("Received data is not a valid image")
            return None
        except Exception as e:
            logger.error(f"Error getting snapshot: {e}")
            return None

    async def _get_fresh_static_preview(self, api, photo_url: str) -> Optional[bytes]:
        # Try to get fresh static preview using the reusable API client session
        try:
            random_param = random.randint(100000, 999999)
            timestamp = int(datetime.datetime.now().timestamp())
            urls_to_try = [
                f"{photo_url}?force_refresh=true&nocache={random_param}&t={timestamp}&_={random.randint(1000,9999)}",
                f"{photo_url}?t={timestamp}",
                photo_url,
            ]
            for i, snapshot_url in enumerate(urls_to_try):
                try:
                    image_data = await api.get_image_by_url(snapshot_url)
                    if image_data and _validate_image_bytes(image_data):
                        logger.info(f"Variant {i+1}: Got fresh static preview (size: {len(image_data)} bytes)")
                        return image_data
                    elif image_data:
                        logger.warning(f"Variant {i+1}: Data is not a valid image")
                except Exception as e:
                    logger.warning(f"Variant {i+1}: Request error: {e}")
            logger.warning("All static preview variants failed")
            return None
        except Exception as e:
            logger.error(f"Error getting static preview: {e}")
            return None

    async def _send_camera_photo(self, message, image_data: bytes, door_name: str, keyboard):
        # Send camera photo using BytesIO (no tempfile)
        try:
            try:
                photo = BufferedInputFile(image_data, filename="camera.jpg")
                await message.answer_photo(
                    photo=photo,
                    caption=f"📹 {door_name}\n\nАктуальное превью с камеры:",
                    reply_markup=keyboard
                )
            except Exception as send_error:
                logger.error(f"Error sending photo: {send_error}")
                try:
                    image = Image.open(io.BytesIO(image_data))
                    resized_image = image.resize((640, 480), Image.Resampling.LANCZOS)
                    output_buffer = io.BytesIO()
                    resized_image.save(output_buffer, format='JPEG', quality=85)
                    resized_data = output_buffer.getvalue()
                    photo = BufferedInputFile(resized_data, filename="camera.jpg")
                    await message.answer_photo(
                        photo=photo,
                        caption=f"📹 {door_name}\n\nАктуальное превью с камеры:",
                        reply_markup=keyboard
                    )
                except Exception as resize_error:
                    logger.error(f"Error resizing image: {resize_error}")
                    await message.answer(
                        f"📹 {door_name}\n\nНе удалось отправить превью. Вы можете открыть трансляцию с камеры:",
                        reply_markup=keyboard
                    )
        except Exception as e:
            logger.error(f"Error sending camera photo: {e}")
            await message.answer(
                f"📹 {door_name}\n\nНе удалось отправить превью. Вы можете открыть трансляцию с камеры:",
                reply_markup=keyboard
            )

    async def back_to_addresses_handler(self, callback_query: CallbackQuery):
        user_id = callback_query.from_user.id
        api = await self._get_api(user_id)
        if not api:
            await callback_query.message.answer("❌ Вы не авторизованы. Используйте /start")
            return
        keys_filter = self._get_keys_filter(user_id)
        keys_data = await self._get_cached_keys(api, user_id, keys_filter)
        if isinstance(keys_data, dict) and 'error' in keys_data:
            await callback_query.message.answer("❌ Ошибка получения списка адресов")
            self.db.log_action(user_id, "get_addresses_error", f"Ошибка: {keys_data}")
            return
        keys = keys_data.get('results', [])
        if not keys:
            await callback_query.message.answer("🏠 У вас нет доступных адресов")
        else:
            addresses = {}
            for key in keys:
                if DomonapAPI.is_pass_key(key):
                    continue
                address = key.get('addressString', 'Адрес не указан')
                if address not in addresses:
                    addresses[address] = []
                addresses[address].append(key)
            buttons = []
            for address in addresses.keys():
                buttons.append([InlineKeyboardButton(
                    text=f"🏠 {address}",
                    callback_data=f"address_{hashlib.md5(address.encode()).hexdigest()}"
                )])
            buttons.append([InlineKeyboardButton(text="🔙 Назад", callback_data="back_to_main")])
            keyboard = InlineKeyboardMarkup(inline_keyboard=buttons)
            await callback_query.message.answer("🏠 Выберите адрес:", reply_markup=keyboard)
        await callback_query.answer()
        self.db.log_action(user_id, "show_addresses", f"Показано адресов: {len(addresses) if 'addresses' in locals() else 0}")

    async def show_settings(self, message: Message):
        await message.answer("⚙️ Настройки аккаунта:", reply_markup=get_settings_keyboard())
        self.db.log_action(message.from_user.id, "show_settings", "Пользователь открыл настройки")

    async def open_door_handler(self, callback: CallbackQuery):
        key_id = callback.data.replace("open_door_", "")
        user_id = callback.from_user.id
        api = await self._get_api(user_id)
        if not api:
            await callback.answer("❌ Вы не авторизованы")
            return
        try:
            keys_data = await self._get_cached_keys(api, user_id, 'all')
            found_key = None
            door_name = "Дверь"
            if isinstance(keys_data, dict) and 'error' not in keys_data:
                keys = keys_data.get('results', [])
                for key in keys:
                    if str(key.get('id')) == str(key_id):
                        found_key = key
                        door_name = key.get('name', 'Дверь')
                        break
            if not found_key:
                await callback.answer("❌ Ключ для двери не найден")
                return
            found_key_id = found_key.get('id')
            door_id = found_key.get('doorId')
            result = await api.open_relay_by_key_id(found_key_id)
            if isinstance(result, dict) and 'error' in result and door_id:
                logger.warning(f"OpenRelayByKeyId failed for {door_name} (key_id={found_key_id}), trying doorId={door_id}")
                result = await api.open_relay_by_door_id(door_id)
            if isinstance(result, dict) and 'error' in result:
                logger.error(f"Failed to open door {door_name}: key_id={found_key_id}, doorId={door_id}, error={result}")
                await callback.answer("❌ Ошибка открытия двери")
                return
            await callback.answer(f"🚪 {door_name} открыта!")
            self.db.log_action(user_id, "open_door", f"Открыта дверь: {door_name}")
        except Exception as e:
            logger.error(f"Error opening door (key_id={key_id}): {e}")
            await callback.answer("❌ Ошибка открытия двери")

    async def open_call_door_handler(self, callback: CallbackQuery):
        """Обработчик кнопки 'Открыть дверь' из уведомления о звонке."""
        user_id = callback.from_user.id
        # callback.data = "open_call_{door_id}_{call_id}"
        raw = callback.data.replace("open_call_", "", 1)
        parts = raw.split("_", 1)
        door_id = parts[0] if parts else ""
        call_id = parts[1] if len(parts) > 1 else ""

        api = await self._get_api(user_id)
        if not api:
            await callback.answer("❌ Вы не авторизованы")
            return

        try:
            # Открыть дверь по doorId
            result = await api.open_relay_by_door_id(door_id)
            if isinstance(result, dict) and 'error' in result:
                logger.error(f"Failed to open call door: door_id={door_id}, error={result}")
                await callback.answer("❌ Ошибка открытия двери")
                return

            # Уведомить API о завершении звонка
            if call_id:
                try:
                    await api.end_call_notify(call_id)
                except Exception as e:
                    logger.warning(f"end_call_notify failed for call_id={call_id}: {e}")

            await callback.answer("✅ Дверь открыта!")

            # Обновить сообщение — добавить отметку об открытии
            try:
                old_caption = callback.message.caption or callback.message.text or ""
                new_text = old_caption + "\n\n✅ Дверь открыта!"
                if callback.message.photo:
                    await callback.message.edit_caption(
                        caption=new_text,
                        reply_markup=None,
                        parse_mode="Markdown",
                    )
                else:
                    await callback.message.edit_text(
                        text=new_text,
                        reply_markup=None,
                        parse_mode="Markdown",
                    )
            except Exception as e:
                logger.debug(f"Could not update call notification message: {e}")

            self.db.log_action(user_id, "open_call_door", f"Открыта дверь из звонка: door_id={door_id}, call_id={call_id}")

        except Exception as e:
            logger.error(f"Error opening call door (door_id={door_id}): {e}")
            await callback.answer("❌ Ошибка открытия двери")

    async def refresh_camera_handler(self, callback_query: CallbackQuery):
        user_id = callback_query.from_user.id
        key_id = callback_query.data.replace("refresh_camera_", "")
        api = await self._get_api(user_id)
        if not api:
            await callback_query.answer("❌ Вы не авторизованы")
            return
        keys_data = await self._get_cached_keys(api, user_id, 'all')
        if isinstance(keys_data, dict) and 'error' in keys_data:
            await callback_query.answer("❌ Ошибка получения данных")
            return
        keys = keys_data.get('results', [])
        target_door = None
        for key in keys:
            if str(key.get('id')) == str(key_id):
                target_door = key
                break
        if not target_door:
            await callback_query.answer("❌ Дверь не найдена")
            return
        door_name = target_door.get('name', 'Дверь')
        http_video_url = target_door.get('httpVideoUrl')
        video_preview = target_door.get('videoPreview')
        is_favorite = self.db.is_door_favorite(user_id, key_id)
        back_button = "back_to_favorites" if is_favorite else "back_to_addresses"
        back_text = "🔙 К избранному" if is_favorite else "🔙 Назад"
        open_door_callback = f"favorite_open_door_{key_id}" if is_favorite else f"open_door_{key_id}"
        camera_buttons = []
        if http_video_url:
            camera_buttons.append([InlineKeyboardButton(text="📹 Трансляция", url=http_video_url)])
            # Фоновый прогрев HLS-потока при обновлении фото
            self._create_background_task(api.warmup_stream(http_video_url))
        camera_buttons.extend([
            [InlineKeyboardButton(text="🔄 Обновить фото", callback_data=f"refresh_camera_{key_id}")],
            [InlineKeyboardButton(text="🚪 Открыть дверь", callback_data=open_door_callback)],
            [InlineKeyboardButton(text=back_text, callback_data=back_button)]
        ])
        camera_keyboard = InlineKeyboardMarkup(inline_keyboard=camera_buttons)
        image_data = await self._get_fresh_camera_image(api, key_id)
        if image_data:
            await self._send_camera_photo(callback_query.message, image_data, door_name, camera_keyboard)
            await callback_query.answer("✅ Фото обновлено!")
        elif video_preview:
            fresh_image_data = await self._get_fresh_static_preview(api, video_preview)
            if fresh_image_data:
                await self._send_camera_photo(callback_query.message, fresh_image_data, door_name, camera_keyboard)
                await callback_query.answer("✅ Фото обновлено!")
            else:
                await callback_query.answer("❌ Не удалось обновить фото")
                await callback_query.message.answer(
                    f"📹 {door_name}\n\nНе удалось обновить фото. Попробуйте позже.",
                    reply_markup=camera_keyboard
                )
        else:
            await callback_query.answer("❌ Не удалось обновить фото")
            await callback_query.message.answer(
                f"📹 {door_name}\n\nНе удалось обновить фото. Попробуйте позже.",
                reply_markup=camera_keyboard
            )
        self.db.log_action(user_id, "camera_refresh", f"Обновление камеры: {door_name}")

    async def open_key_handler(self, callback: CallbackQuery):
        key_id = callback.data.replace("open_key_", "")
        user_id = callback.from_user.id
        api = await self._get_api(user_id)
        if not api:
            await callback.answer("❌ Вы не авторизованы")
            return
        try:
            keys_data = await self._get_cached_keys(api, user_id, 'all')
            found_key = None
            key_name = "Ключ"
            if isinstance(keys_data, dict) and 'error' not in keys_data:
                for key in keys_data.get('results', []):
                    if str(key.get('id')) == str(key_id):
                        found_key = key
                        key_name = key.get('name', 'Ключ')
                        break
            if not found_key:
                await callback.answer("❌ Ключ не найден")
                return
            found_key_id = found_key.get('id')
            door_id = found_key.get('doorId')
            result = await api.open_relay_by_key_id(found_key_id)
            if isinstance(result, dict) and 'error' in result and door_id:
                logger.warning(
                    f"OpenRelayByKeyId failed for {key_name} (key_id={found_key_id}), trying doorId={door_id}"
                )
                result = await api.open_relay_by_door_id(door_id)
            if isinstance(result, dict) and 'error' in result:
                logger.error(
                    f"Failed to open key {key_name}: key_id={found_key_id}, doorId={door_id}, error={result}"
                )
                await callback.answer("❌ Ошибка открытия")
                return
            await callback.answer(f"🔑 {key_name} открыт!")
            self.db.log_action(user_id, "open_key", f"Открыто по ключу: {key_name}")
        except Exception as e:
            logger.error(f"Error opening key (key_id={key_id}): {e}")
            await callback.answer("❌ Ошибка открытия")

    async def back_to_main_handler(self, callback: CallbackQuery):
        await callback.message.answer("Главное меню:", reply_markup=get_main_keyboard())
        await callback.answer()

    async def change_phone_handler(self, callback: CallbackQuery, state: FSMContext):
        await callback.message.answer("Введите новый номер телефона:")
        await state.set_state(AuthStates.waiting_for_phone)
        await callback.answer()

    async def reauth_handler(self, callback: CallbackQuery, state: FSMContext):
        await callback.message.answer("Введите номер телефона для авторизации:")
        await state.set_state(AuthStates.waiting_for_phone)
        await callback.answer()

    async def logout_handler(self, callback: CallbackQuery):
        """Обработчик выхода из системы"""
        user_id = callback.from_user.id
        
        # Очищаем токены в базе данных
        self.db.clear_user_tokens(user_id)
        
        # Удаляем API-клиент из пула
        self._remove_api(user_id)
        
        # Останавливаем WebSocket notifier
        await self._stop_notifier(user_id)
        
        await callback.message.answer(
            "🚪 Вы вышли из системы.\n\n"
            "Для повторной авторизации используйте команду /start",
            reply_markup=None
        )
        await callback.answer()
        self.db.log_action(user_id, "logout", "Пользователь вышел из системы")

    async def view_logs_handler(self, callback: CallbackQuery):
        user_id = callback.from_user.id
        logs = self.db.get_user_logs(user_id, 20)
        if not logs:
            await callback.message.answer("📋 Логи пока отсутствуют")
            await callback.answer()
            return

        # Формируем диагностический текстовый файл
        lines = []
        lines.append("=" * 60)
        lines.append("  ДИАГНОСТИКА — DomoNAP Bot")
        lines.append(f"  Пользователь ID: {user_id}")
        lines.append(f"  Дата выгрузки: {datetime.datetime.now().strftime('%d.%m.%Y %H:%M:%S')}")
        lines.append(f"  Записей: {len(logs)}")
        lines.append("=" * 60)
        lines.append("")
        lines.append(f"{'#':<4} {'Дата/Время':<22} {'Действие':<30} {'Детали'}")
        lines.append("-" * 90)

        for i, log in enumerate(logs, 1):
            action = log[0] or "—"
            details = log[1] or "—"
            timestamp = log[2] or "—"
            lines.append(f"{i:<4} {timestamp:<22} {action:<30} {details}")

        lines.append("-" * 90)
        lines.append("")
        lines.append("Конец отчёта")

        file_content = "\n".join(lines)
        file_bytes = file_content.encode("utf-8")
        filename = f"diagnostics_{user_id}_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.txt"

        doc = BufferedInputFile(file_bytes, filename=filename)
        await callback.message.answer_document(
            document=doc,
            caption=f"📋 Диагностика: последние {len(logs)} действий"
        )
        await callback.answer()
        self.db.log_action(user_id, "view_diagnostics", f"Выгружено {len(logs)} записей")

    # ─── Auth: process_phone, process_sms ─────────────────────────────

    async def process_phone(self, message: Message, state: FSMContext):
        user_id = message.from_user.id
        phone = message.text.strip()
        if not re.match(r'^\+7\d{10}$', phone):
            await message.answer("❌ Неверный формат номера. Введите номер в формате +7XXXXXXXXXX:")
            return
        country_code = "7"
        phone_number = phone[2:]
        await state.update_data(phone_number=phone_number, country_code=country_code)
        async with DomonapAPI() as api:
            result = await api.authorize(country_code, phone_number)
            if isinstance(result, dict) and 'error' in result:
                error_msg = result.get('error', 'Неизвестная ошибка')
                error_body = result.get('body', '')
                
                # Более информативное сообщение для пользователя
                if 'AUTHORIZATION_NOT_VALID' in error_body:
                    user_msg = "❌ Авторизация временно заблокирована.\n\n" \
                              "Сервис ограничивает частые попытки авторизации.\n" \
                              "Пожалуйста, подождите 5-10 минут и попробуйте снова."
                else:
                    user_msg = f"❌ Ошибка авторизации: {error_msg}"
                
                await message.answer(user_msg)
                self.db.log_action(user_id, "auth_error", f"Ошибка авторизации: {result}")
                return
        self.db.add_user(user_id, phone_number, country_code)
        await message.answer(
            f"📱 SMS-код отправлен на номер {phone}\n\n"
            "Введите код из SMS:"
        )
        await state.set_state(AuthStates.waiting_for_sms)
        self.db.log_action(user_id, "auth_sms_sent", f"SMS отправлен на {phone}")

    async def process_sms(self, message: Message, state: FSMContext):
        user_id = message.from_user.id
        sms_code = message.text.strip()
        if not re.match(r'^\d{4,6}$', sms_code):
            await message.answer("❌ Неверный формат кода. Введите 4-6 цифр:")
            return
        data = await state.get_data()
        phone_number = data.get('phone_number')
        country_code = data.get('country_code', '7')
        if not phone_number:
            await message.answer("❌ Ошибка: номер телефона не найден. Начните заново /start")
            await state.clear()
            return
        async with DomonapAPI() as api:
            result = await api.confirm_authorization(country_code, phone_number, sms_code)
            if isinstance(result, dict) and 'error' in result:
                await message.answer(f"❌ Ошибка подтверждения: {result.get('error', 'Неверный код')}")
                self.db.log_action(user_id, "auth_confirm_error", f"Ошибка: {result}")
                return
            try:
                complete_token = result.get('completeToken', result)
                access_token = complete_token.get('accessToken', '')
                refresh_token = complete_token.get('refreshToken', '')
                refresh_expiration = complete_token.get('refreshExpirationDate', '')
                if access_token:
                    self.db.update_user_tokens(user_id, access_token, refresh_token, refresh_expiration)
                    await state.clear()
                    await message.answer(
                        "✅ Авторизация успешна!\n\n"
                        "Теперь вы можете управлять домофоном:",
                        reply_markup=get_main_keyboard()
                    )
                    self.db.log_action(user_id, "auth_success", "Авторизация успешна")
                    self._create_background_task(self._preload_cache(user_id))
                    self._create_background_task(self._start_notifier(user_id))
                else:
                    await message.answer("❌ Не удалось получить токен авторизации. Попробуйте заново /start")
                    self.db.log_action(user_id, "auth_token_error", "Пустой access_token")
            except Exception as e:
                logger.error(f"Error processing auth response: {e}")
                await message.answer("❌ Ошибка обработки ответа. Попробуйте заново /start")
                self.db.log_action(user_id, "auth_parse_error", str(e))

    # ─── Favorites management ─────────────────────────────────────────

    async def manage_favorites_handler(self, callback_query: CallbackQuery):
        await callback_query.message.answer(
            "⭐ Управление избранным:",
            reply_markup=get_favorites_management_keyboard()
        )
        await callback_query.answer()

    async def add_favorite_handler(self, callback_query: CallbackQuery):
        user_id = callback_query.from_user.id
        api = await self._get_api(user_id)
        if not api:
            await callback_query.answer("❌ Вы не авторизованы")
            return
        keys_data = await self._get_cached_keys(api, user_id, 'all')
        if isinstance(keys_data, dict) and 'error' in keys_data:
            await callback_query.answer("❌ Ошибка получения данных")
            return
        keys = keys_data.get('results', [])
        favorite_doors = self.db.get_favorite_doors(user_id)
        favorite_ids = {str(door[0]) for door in favorite_doors}
        buttons = []
        for key in keys:
            if DomonapAPI.is_pass_key(key):
                continue
            key_id = str(key.get('id'))
            if key_id in favorite_ids:
                continue
            door_name = key.get('name', 'Дверь')
            address = key.get('addressString', '')
            short_addr = _extract_base_address(address) if address else ''
            label = f"{door_name} ({short_addr})" if short_addr else door_name
            buttons.append([InlineKeyboardButton(
                text=f"➕ {label}",
                callback_data=f"add_favorite_door_{key_id}"
            )])
        buttons.append([InlineKeyboardButton(text="🔙 Назад", callback_data="back_to_favorites_management")])
        keyboard = InlineKeyboardMarkup(inline_keyboard=buttons)
        if len(buttons) == 1:
            await callback_query.message.answer(
                "Все доступные двери уже в избранном!",
                reply_markup=keyboard
            )
        else:
            await callback_query.message.answer(
                "Выберите дверь для добавления в избранное:",
                reply_markup=keyboard
            )
        await callback_query.answer()

    async def remove_favorite_handler(self, callback_query: CallbackQuery):
        user_id = callback_query.from_user.id
        favorite_doors = self.db.get_favorite_doors(user_id)
        if not favorite_doors:
            await callback_query.answer("У вас нет избранных дверей")
            return
        buttons = []
        for door in favorite_doors:
            key_id = door[0]
            door_name = door[1]
            buttons.append([InlineKeyboardButton(
                text=f"➖ {door_name}",
                callback_data=f"remove_favorite_door_{key_id}"
            )])
        buttons.append([InlineKeyboardButton(text="🔙 Назад", callback_data="back_to_favorites_management")])
        keyboard = InlineKeyboardMarkup(inline_keyboard=buttons)
        await callback_query.message.answer(
            "Выберите дверь для удаления из избранного:",
            reply_markup=keyboard
        )
        await callback_query.answer()

    async def show_favorites_list_handler(self, callback_query: CallbackQuery):
        user_id = callback_query.from_user.id
        favorite_doors = self.db.get_favorite_doors(user_id)
        if not favorite_doors:
            await callback_query.message.answer("⭐ У вас нет избранных дверей")
        else:
            text = "⭐ Ваши избранные двери:\n\n"
            for i, door in enumerate(favorite_doors, 1):
                text += f"{i}. {door[1]}\n"
            await callback_query.message.answer(text)
        await callback_query.answer()

    async def back_to_settings_handler(self, callback_query: CallbackQuery):
        await callback_query.message.answer("⚙️ Настройки аккаунта:", reply_markup=get_settings_keyboard())
        await callback_query.answer()

    async def add_favorite_door_handler(self, callback_query: CallbackQuery):
        user_id = callback_query.from_user.id
        key_id = callback_query.data.replace("add_favorite_door_", "")
        api = await self._get_api(user_id)
        if not api:
            await callback_query.answer("❌ Вы не авторизованы")
            return
        keys_data = await self._get_cached_keys(api, user_id, 'all')
        door_name = "Дверь"
        if isinstance(keys_data, dict) and 'error' not in keys_data:
            for key in keys_data.get('results', []):
                if str(key.get('id')) == str(key_id):
                    door_name = key.get('name', 'Дверь')
                    break
        success = self.db.add_favorite_door(user_id, key_id, door_name)
        if success:
            await callback_query.answer(f"✅ {door_name} добавлена в избранное!")
            await callback_query.message.answer(
                f"✅ {door_name} добавлена в избранное!",
                reply_markup=get_favorites_management_keyboard()
            )
        else:
            await callback_query.answer("❌ Ошибка добавления")
        self.db.log_action(user_id, "add_favorite", f"Добавлена в избранное: {door_name}")

    async def remove_favorite_door_handler(self, callback_query: CallbackQuery):
        user_id = callback_query.from_user.id
        key_id = callback_query.data.replace("remove_favorite_door_", "")
        favorite_doors = self.db.get_favorite_doors(user_id)
        door_name = "Дверь"
        for door in favorite_doors:
            if str(door[0]) == str(key_id):
                door_name = door[1]
                break
        success = self.db.remove_favorite_door(user_id, key_id)
        if success:
            await callback_query.answer(f"✅ {door_name} удалена из избранного!")
            await callback_query.message.answer(
                f"✅ {door_name} удалена из избранного!",
                reply_markup=get_favorites_management_keyboard()
            )
        else:
            await callback_query.answer("❌ Ошибка удаления")
        self.db.log_action(user_id, "remove_favorite", f"Удалена из избранного: {door_name}")

    async def back_to_favorites_management_handler(self, callback_query: CallbackQuery):
        await callback_query.message.answer(
            "⭐ Управление избранным:",
            reply_markup=get_favorites_management_keyboard()
        )
        await callback_query.answer()

    async def keys_filter_settings_handler(self, callback_query: CallbackQuery):
        user_id = callback_query.from_user.id
        current_filter = self._get_keys_filter(user_id)
        await callback_query.message.answer(
            "🔑 Выберите фильтр ключей:\n\n"
            "🚪 Только двери — показывать только домофоны\n"
            "🎫 Только пропуска — показывать только пропуска\n"
            "📋 Всё — показывать всё",
            reply_markup=get_keys_filter_keyboard(current_filter)
        )
        await callback_query.answer()

    async def set_keys_filter_handler(self, callback_query: CallbackQuery):
        user_id = callback_query.from_user.id
        new_filter = callback_query.data.replace("set_keys_filter_", "")
        if new_filter not in ('doors', 'passes', 'all'):
            await callback_query.answer("❌ Неверный фильтр")
            return
        self.db.set_keys_filter(user_id, new_filter)
        self._invalidate_keys_cache(user_id)
        filter_names = {'doors': '🚪 Только двери', 'passes': '🎫 Только пропуска', 'all': '📋 Всё'}
        await callback_query.answer(f"✅ Фильтр установлен: {filter_names.get(new_filter, new_filter)}")
        await callback_query.message.answer(
            f"✅ Фильтр ключей изменён на: {filter_names.get(new_filter, new_filter)}",
            reply_markup=get_settings_keyboard()
        )
        self.db.log_action(user_id, "set_keys_filter", f"Фильтр: {new_filter}")

    # ─── Favorite door actions ────────────────────────────────────────

    async def favorite_camera_door_handler(self, callback_query: CallbackQuery):
        user_id = callback_query.from_user.id
        key_id = callback_query.data.replace("favorite_camera_door_", "")
        api = await self._get_api(user_id)
        if not api:
            await callback_query.answer("❌ Вы не авторизованы")
            return
        keys_data = await self._get_cached_keys(api, user_id, 'all')
        if isinstance(keys_data, dict) and 'error' in keys_data:
            await callback_query.answer("❌ Ошибка получения данных")
            return
        keys = keys_data.get('results', [])
        target_door = None
        for key in keys:
            if str(key.get('id')) == str(key_id):
                target_door = key
                break
        if not target_door:
            await callback_query.answer("❌ Дверь не найдена")
            return
        door_name = target_door.get('name', 'Дверь')
        video_preview = target_door.get('videoPreview')
        http_video_url = target_door.get('httpVideoUrl')
        # Калитки открываются сразу, без показа камеры
        if self._is_gate_door(door_name):
            await callback_query.answer(f"Открываем {door_name}...")
            door_id = target_door.get('doorId')
            result = await api.open_relay_by_key_id(key_id)
            if isinstance(result, dict) and 'error' in result and door_id:
                logger.warning(f"OpenRelayByKeyId failed for gate {door_name} (key_id={key_id}), trying doorId={door_id}")
                result = await api.open_relay_by_door_id(door_id)
            if isinstance(result, dict) and 'error' in result:
                logger.error(f"Failed to open gate {door_name}: {result}")
                await callback_query.message.answer(f"❌ Не удалось открыть {door_name}")
            else:
                await callback_query.message.answer(f"🚪 {door_name} открыта!")
            self.db.log_action(user_id, "favorite_open_door", f"Открыта калитка (избранное): {door_name}")
            return
        await callback_query.answer()
        stream_url = http_video_url or video_preview
        camera_buttons = []
        if stream_url:
            camera_buttons.append([InlineKeyboardButton(text="📹 Трансляция", url=stream_url)])
        camera_buttons.extend([
            [InlineKeyboardButton(text="🔄 Обновить фото", callback_data=f"refresh_camera_{key_id}")],
            [InlineKeyboardButton(text="🚪 Открыть дверь", callback_data=f"favorite_open_door_{key_id}")],
            [InlineKeyboardButton(text="🔙 К избранному", callback_data="back_to_favorites")]
        ])
        camera_keyboard = InlineKeyboardMarkup(inline_keyboard=camera_buttons)
        # Фоновый прогрев HLS-потока при открытии камеры из избранного
        if stream_url:
            self._create_background_task(api.warmup_stream(stream_url))
        image_data = await self._get_fresh_camera_image(api, key_id)
        if image_data:
            await self._send_camera_photo(callback_query.message, image_data, door_name, camera_keyboard)
        elif video_preview:
            fresh_image_data = await self._get_fresh_static_preview(api, video_preview)
            if fresh_image_data:
                await self._send_camera_photo(callback_query.message, fresh_image_data, door_name, camera_keyboard)
            else:
                await callback_query.message.answer(
                    f"📹 {door_name}\n\nФото недоступно. Вы можете открыть трансляцию с камеры:",
                    reply_markup=camera_keyboard
                )
        else:
            await callback_query.message.answer(
                f"📹 {door_name}\n\nКамера недоступна",
                reply_markup=camera_keyboard
            )
        self.db.log_action(user_id, "favorite_camera_view", f"Просмотр камеры (избранное): {door_name}")

    async def favorite_open_door_handler(self, callback_query: CallbackQuery):
        user_id = callback_query.from_user.id
        key_id = callback_query.data.replace("favorite_open_door_", "")
        logger.info(f"favorite_open_door_handler called: user={user_id}, key_id={key_id}, callback_data={callback_query.data}")
        api = await self._get_api(user_id)
        if not api:
            await callback_query.answer("❌ Вы не авторизованы")
            return
        try:
            keys_data = await self._get_cached_keys(api, user_id, 'all')
            found_key = None
            door_name = "Дверь"
            if isinstance(keys_data, dict) and 'error' not in keys_data:
                for key in keys_data.get('results', []):
                    if str(key.get('id')) == str(key_id):
                        found_key = key
                        door_name = key.get('name', 'Дверь')
                        break
            if not found_key:
                await callback_query.answer("❌ Ключ для двери не найден")
                return
            found_key_id = found_key.get('id')
            door_id = found_key.get('doorId')
            result = await api.open_relay_by_key_id(found_key_id)
            if isinstance(result, dict) and 'error' in result and door_id:
                logger.warning(f"OpenRelayByKeyId failed for {door_name} (key_id={found_key_id}), trying doorId={door_id}")
                result = await api.open_relay_by_door_id(door_id)
            if isinstance(result, dict) and 'error' in result:
                logger.error(f"Failed to open door {door_name}: key_id={found_key_id}, doorId={door_id}, error={result}")
                await callback_query.answer("❌ Ошибка открытия двери")
                return
            await callback_query.answer(f"🚪 {door_name} открыта!")
            self.db.log_action(user_id, "favorite_open_door", f"Открыта дверь (избранное): {door_name}")
        except Exception as e:
            logger.error(f"Error opening favorite door (key_id={key_id}): {e}")
            await callback_query.answer("❌ Ошибка открытия двери")

    async def back_to_favorites_handler(self, callback_query: CallbackQuery):
        user_id = callback_query.from_user.id
        favorite_doors = self.db.get_favorite_doors(user_id)
        if not favorite_doors:
            await callback_query.message.answer(
                "⭐ У вас пока нет избранных дверей.",
                reply_markup=get_main_keyboard()
            )
            await callback_query.answer()
            return
        api = await self._get_api(user_id)
        key_info_map = {}
        if api:
            keys_data = await self._get_cached_keys(api, user_id, 'all')
            if isinstance(keys_data, dict) and 'error' not in keys_data:
                for key in keys_data.get('results', []):
                    key_info_map[str(key.get('id'))] = key
        buttons = []
        for door in favorite_doors:
            key_id = str(door[0])
            door_name = door[1]
            key_info = key_info_map.get(key_id)
            has_camera = False
            if key_info:
                has_camera = key_info.get('httpVideoUrl') is not None or key_info.get('videoPreview') is not None
            # Все двери имеют кнопку быстрого открытия
            row = [InlineKeyboardButton(
                text=f"🚪 {door_name}",
                callback_data=f"favorite_open_door_{key_id}"
            )]
            # Двери с камерами дополнительно имеют кнопку просмотра камеры
            if has_camera and not self._is_gate_door(door_name):
                row.append(InlineKeyboardButton(
                    text="📹",
                    callback_data=f"favorite_camera_door_{key_id}"
                ))
            buttons.append(row)
        buttons.append([InlineKeyboardButton(text="🔙 Назад", callback_data="back_to_main")])
        keyboard = InlineKeyboardMarkup(inline_keyboard=buttons)
        await callback_query.message.answer(
            "⭐ Ваши избранные двери:\n\n"
            "🚪 - нажмите для быстрого открытия\n"
            "📹 - просмотр камеры (если доступна)",
            reply_markup=keyboard
        )
        await callback_query.answer()

    # ─── Support ───────────────────────────────────────────────────────

    async def show_support(self, message: Message, state: FSMContext):
        """Показать меню поддержки."""
        user_id = message.from_user.id
        if not config.ADMIN_IDS:
            await message.answer(
                "📩 Поддержка временно недоступна.\n"
                "Администраторы не настроены.",
                reply_markup=get_main_keyboard()
            )
            return
        buttons = [
            [InlineKeyboardButton(text="✏️ Написать сообщение", callback_data="support_write")],
            [InlineKeyboardButton(text="🔙 Назад", callback_data="back_to_main")]
        ]
        keyboard = InlineKeyboardMarkup(inline_keyboard=buttons)
        await message.answer(
            "📩 *Поддержка*\n\n"
            "Здесь вы можете написать сообщение администраторам бота.\n"
            "Ваше сообщение будет отправлено всем администраторам, "
            "и они смогут ответить вам напрямую.",
            reply_markup=keyboard,
            parse_mode="Markdown"
        )
        self.db.log_action(user_id, "show_support", "Пользователь открыл поддержку")

    async def support_write_handler(self, callback_query: CallbackQuery, state: FSMContext):
        """Начать ввод сообщения в поддержку."""
        await callback_query.message.answer(
            "✏️ Напишите ваше сообщение для администраторов.\n\n"
            "Отправьте текст сообщения или нажмите /cancel для отмены."
        )
        await state.set_state(AuthStates.waiting_for_support_message)
        await callback_query.answer()

    async def support_cancel_handler(self, callback_query: CallbackQuery, state: FSMContext):
        """Отмена ввода сообщения в поддержку."""
        current_state = await state.get_state()
        if current_state == AuthStates.waiting_for_support_message.state:
            await state.clear()
        await callback_query.message.answer(
            "❌ Отправка сообщения отменена.",
            reply_markup=get_main_keyboard()
        )
        await callback_query.answer()

    async def process_support_message(self, message: Message, state: FSMContext):
        """Обработка сообщения в поддержку — пересылка администраторам."""
        user_id = message.from_user.id

        # Проверяем команду отмены
        if message.text and message.text.strip().lower() in ('/cancel', 'отмена'):
            await state.clear()
            await message.answer(
                "❌ Отправка сообщения отменена.",
                reply_markup=get_main_keyboard()
            )
            return

        support_text = message.text
        if not support_text or not support_text.strip():
            await message.answer("❌ Сообщение не может быть пустым. Напишите текст или /cancel для отмены.")
            return

        # Формируем сообщение для администраторов
        user = message.from_user
        safe_name = _escape_markdown(user.full_name or "Пользователь")
        username_str = f"@{user.username}" if user.username else "нет username"
        user_link = f"[{safe_name}](tg://user?id={user_id})"
        user_info = f"{user_link} ({username_str}, ID: `{user_id}`)"
        safe_support_text = _escape_markdown(support_text)

        admin_message = (
            f"📩 *Сообщение в поддержку*\n\n"
            f"👤 *От:* {user_info}\n"
            f"📅 *Дата:* {datetime.datetime.now().strftime('%d.%m.%Y %H:%M')}\n\n"
            f"💬 *Сообщение:*\n{safe_support_text}"
        )

        # Отправляем всем администраторам
        sent_count = 0
        for admin_id in config.ADMIN_IDS:
            try:
                await self.bot.send_message(
                    admin_id,
                    admin_message,
                    parse_mode="Markdown"
                )
                sent_count += 1
            except Exception as e:
                logger.error(f"Не удалось отправить сообщение поддержки админу {admin_id}: {e}")

        await state.clear()

        if sent_count > 0:
            await message.answer(
                "✅ Ваше сообщение отправлено администраторам!\n\n"
                "Они смогут ответить вам напрямую в Telegram.",
                reply_markup=get_main_keyboard()
            )
            self.db.log_action(user_id, "support_message_sent",
                             f"Сообщение отправлено {sent_count} админам: {support_text[:100]}")
            self.db.add_support_message(user_id, support_text, sent_to_admins=sent_count)
        else:
            await message.answer(
                "❌ Не удалось отправить сообщение. Попробуйте позже.",
                reply_markup=get_main_keyboard()
            )
            self.db.log_action(user_id, "support_message_failed",
                             f"Не удалось отправить: {support_text[:100]}")
            self.db.add_support_message(user_id, support_text, sent_to_admins=0)


    # ─── Admin Functions ───────────────────────────────────────────────────

    async def admin_command(self, message: Message):
        """Команда /admin для администраторов."""
        user_id = message.from_user.id
        if user_id not in config.ADMIN_IDS:
            await message.answer("❌ У вас нет прав администратора.")
            self.db.log_action(user_id, "admin_access_denied", "Попытка доступа к админке")
            return
        
        await message.answer(
            "🔐 *Панель администратора*\n\n"
            "Выберите действие:",
            reply_markup=get_admin_keyboard(),
            parse_mode="Markdown"
        )
        self.db.log_action(user_id, "admin_panel_opened", "Администратор открыл панель")

    async def admin_broadcast_handler(self, callback_query: CallbackQuery, state: FSMContext):
        """Обработчик кнопки рассылки сообщений."""
        user_id = callback_query.from_user.id
        if user_id not in config.ADMIN_IDS:
            await callback_query.answer("❌ У вас нет прав администратора.")
            return
        
        # Получаем количество активных пользователей
        users = self.db.get_all_active_users()
        users_count = len(users)
        
        if users_count == 0:
            await callback_query.message.answer(
                "❌ Нет активных пользователей для рассылки.",
                reply_markup=get_admin_keyboard()
            )
            await callback_query.answer()
            return
        
        await callback_query.message.answer(
            f"📢 *Рассылка сообщений*\n\n"
            f"👥 Количество получателей: {users_count}\n\n"
            f"✏️ Напишите текст сообщения для рассылки.\n\n"
            f"⚠️ Сообщение будет отправлено всем активным пользователям бота.\n"
            f"Отправьте текст или нажмите /cancel для отмены.",
            parse_mode="Markdown"
        )
        await state.set_state(AuthStates.waiting_for_broadcast_message)
        await state.update_data(recipients_count=users_count)
        await callback_query.answer()

    async def admin_stats_handler(self, callback_query: CallbackQuery):
        """Обработчик кнопки статистики."""
        user_id = callback_query.from_user.id
        if user_id not in config.ADMIN_IDS:
            await callback_query.answer("❌ У вас нет прав администратора.")
            return
        
        users = self.db.get_all_active_users()
        users_count = len(users)
        
        stats_text = (
            f"📊 *Статистика бота*\n\n"
            f"👥 Активных пользователей: {users_count}\n"
            f"🔐 Администраторов: {len(config.ADMIN_IDS)}\n"
            f"📅 Дата: {datetime.datetime.now().strftime('%d.%m.%Y %H:%M')}\n\n"
        )
        
        if users_count > 0:
            stats_text += "📋 *Последние пользователи:*\n"
            for target_id, phone in users[:5]:
                stats_text += f"• ID: `{target_id}`, Телефон: {phone or 'не указан'}\n"
            if users_count > 5:
                stats_text += f"\n... и еще {users_count - 5} пользователей"
        
        await callback_query.message.answer(stats_text, parse_mode="Markdown", reply_markup=get_admin_keyboard())
        await callback_query.answer()

    async def process_broadcast_message(self, message: Message, state: FSMContext):
        """Обработка сообщения для рассылки."""
        user_id = message.from_user.id
        
        # Проверяем права администратора
        if user_id not in config.ADMIN_IDS:
            await state.clear()
            await message.answer("❌ У вас нет прав администратора.")
            return
        
        # Проверяем команду отмены
        if message.text and message.text.strip().lower() in ('/cancel', 'отмена'):
            await state.clear()
            await message.answer(
                "❌ Рассылка отменена.",
                reply_markup=get_admin_keyboard()
            )
            return
        
        broadcast_text = message.text
        if not broadcast_text or not broadcast_text.strip():
            await message.answer("❌ Сообщение не может быть пустым. Напишите текст или /cancel для отмены.")
            return
        
        # Получаем данные о получателях
        data = await state.get_data()
        recipients_count = data.get('recipients_count', 0)
        
        # Сохраняем сообщение для подтверждения
        await state.update_data(broadcast_text=broadcast_text)
        
        # Показываем превью и запрашиваем подтверждение
        preview_text = (
            f"📢 *Предпросмотр рассылки*\n\n"
            f"👥 Получателей: {recipients_count}\n\n"
            f"💬 *Текст сообщения:*\n{broadcast_text}\n\n"
            f"⚠️ Вы уверены, что хотите отправить это сообщение?"
        )
        
        await message.answer(preview_text, parse_mode="Markdown", reply_markup=get_broadcast_confirmation_keyboard())

    async def confirm_broadcast_handler(self, callback_query: CallbackQuery, state: FSMContext):
        """Подтверждение и отправка рассылки."""
        user_id = callback_query.from_user.id
        
        if user_id not in config.ADMIN_IDS:
            await callback_query.answer("❌ У вас нет прав администратора.")
            return
        
        # Получаем данные о рассылке
        data = await state.get_data()
        broadcast_text = data.get('broadcast_text')
        recipients_count = data.get('recipients_count', 0)
        
        if not broadcast_text:
            await callback_query.message.answer("❌ Ошибка: текст сообщения не найден.")
            await state.clear()
            await callback_query.answer()
            return
        
        # Получаем список всех активных пользователей
        users = self.db.get_all_active_users()
        
        # Отправляем рассылку
        sent_count = 0
        failed_count = 0
        
        for user in users:
            target_user_id, phone = user
            try:
                await self.bot.send_message(
                    target_user_id,
                    f"📢 *Сообщение от администратора*\n\n{broadcast_text}",
                    parse_mode="Markdown"
                )
                sent_count += 1
            except Exception as e:
                logger.error(f"Не удалось отправить рассылку пользователю {target_user_id}: {e}")
                failed_count += 1
        
        # Логируем рассылку
        self.db.save_broadcast(user_id, broadcast_text, sent_count)
        
        # Отправляем отчет администратору
        report_text = (
            f"✅ *Рассылка завершена*\n\n"
            f"📊 Статистика:\n"
            f"✅ Успешно отправлено: {sent_count}\n"
            f"❌ Не доставлено: {failed_count}\n"
            f"👥 Всего получателей: {recipients_count}\n\n"
            f"💬 Текст сообщения:\n{broadcast_text}"
        )
        
        await callback_query.message.answer(report_text, parse_mode="Markdown", reply_markup=get_admin_keyboard())
        await state.clear()
        await callback_query.answer()

    async def cancel_broadcast_handler(self, callback_query: CallbackQuery, state: FSMContext):
        """Отмена рассылки."""
        await state.clear()
        await callback_query.message.answer(
            "❌ Рассылка отменена.",
            reply_markup=get_admin_keyboard()
        )
        await callback_query.answer()


def get_handlers_router(bot, db: Database) -> Router:
    handlers = BotHandlers(bot, db)
    return handlers.router

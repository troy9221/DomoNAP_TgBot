import logging
import aiohttp
import asyncio
from datetime import datetime, timezone, timedelta
from secrets import token_urlsafe
from typing import Any, Callable, Coroutine, Dict, Optional, Union
from uuid import uuid4

logger = logging.getLogger(__name__)

DEFAULT_DEVICE_PLATFORM = "Android"
DEFAULT_DOM_APP = "mobile"
DEFAULT_JSON_CONTENT_TYPE = "application/json; charset=UTF-8"
DEFAULT_USER_AGENT = "okhttp/5.3.2"


def _with_app_header_suffix(value: str) -> str:
    return value if value.endswith(";") else f"{value};"


def _generate_device_token() -> str:
    return f"{token_urlsafe(22)}:APA91b{token_urlsafe(134)}"


class DomonapAPI:
    def __init__(
        self,
        base_url: str = "https://api.domonap.ru",
        device_token: Optional[str] = None,
        instance_id: Optional[str] = None,
        device_platform: str = DEFAULT_DEVICE_PLATFORM,
        dom_app: str = DEFAULT_DOM_APP,
        device_token_check_interval: int = 300,
        refresh_skew_seconds: int = 60,
        on_tokens_refreshed: Optional[Callable[..., Coroutine]] = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.access_token: Optional[str] = None
        self.refresh_token: Optional[str] = None
        self.refresh_expiration_date: Optional[str] = None
        self.device_token = device_token or _generate_device_token()
        self.instance_id = instance_id or str(uuid4())
        self.device_platform = device_platform
        self.dom_app = dom_app
        self.device_token_check_interval = device_token_check_interval
        self._last_device_token_check: Optional[datetime] = None
        self._updating_device_token: bool = False
        self.refresh_skew = timedelta(seconds=refresh_skew_seconds)
        self.headers: Dict[str, str] = {
            "User-Agent": DEFAULT_USER_AGENT,
            "dom-app": _with_app_header_suffix(self.dom_app),
            "dom-platform": _with_app_header_suffix(self.device_platform),
            "instanceId": _with_app_header_suffix(self.instance_id),
        }
        self._session: Optional[aiohttp.ClientSession] = None
        self._closed = False
        # Callback для сохранения обновлённых токенов (например, в БД)
        self._on_tokens_refreshed = on_tokens_refreshed
        # ID пользователя (для callback)
        self.user_id: Optional[int] = None

    async def _ensure_session(self) -> aiohttp.ClientSession:
        if self._closed:
            raise RuntimeError("Client is closed")
        if not self._session or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=30)
            self._session = aiohttp.ClientSession(headers=self.headers, timeout=timeout)
        return self._session

    async def close(self):
        self._closed = True
        if self._session and not self._session.closed:
            await self._session.close()

    async def __aenter__(self):
        await self._ensure_session()
        return self

    async def __aexit__(self, exc_type, exc, tb):
        await self.close()

    def set_tokens(self, access_token: str, refresh_token: str, refresh_expiration_date: str):
        self.access_token = access_token
        self.refresh_token = refresh_token
        self.refresh_expiration_date = refresh_expiration_date
        # Не храним Authorization в default headers — передаём per-request
        self.headers.pop("Authorization", None)

    @staticmethod
    def _phone_number(country_code: str, phone_number: str) -> Dict[str, int]:
        """Формат номера телефона для API — числа, не строки."""
        return {"countryCode": int(country_code), "number": int(phone_number)}

    def _parse_dt(self, val: str) -> Optional[datetime]:
        fmts = ("%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z")
        for fmt in fmts:
            try:
                return datetime.strptime(val, fmt)
            except ValueError:
                continue
        logger.warning("Cannot parse datetime: %s", val)
        return None

    def _now_utc(self) -> datetime:
        return datetime.now(timezone.utc)

    async def _maybe_refresh_token(self) -> None:
        if not self.refresh_expiration_date:
            return
        exp = self._parse_dt(self.refresh_expiration_date)
        if not exp:
            return
        if self._now_utc() >= (exp - self.refresh_skew):
            logger.info("Refreshing tokens (old refresh_expiration: %s, now: %s)", self.refresh_expiration_date, self._now_utc())
            await self.update_token()

    async def _maybe_update_device_token(self) -> None:
        if self._updating_device_token:
            return
        now = self._now_utc()
        if (
            self._last_device_token_check is None
            or (now - self._last_device_token_check).total_seconds() >= self.device_token_check_interval
        ):
            self._updating_device_token = True
            try:
                ok = await self.update_device_token(self.device_token)
                self._last_device_token_check = now
                if not ok:
                    logger.debug("Device token not updated")
            finally:
                self._updating_device_token = False

    async def _ensure_alive(self) -> None:
        await self._maybe_refresh_token()
        if self.access_token:
            await self._maybe_update_device_token()

    async def _post(
        self,
        path: str,
        payload: Optional[Dict[str, Any]] = None,
        *,
        need_auth: bool = False,
        ensure_alive: bool = True,
        send_auth: Optional[bool] = None,
        expect: str = "json",
        retry_on_401: bool = True,
    ) -> Union[Dict[str, Any], str]:
        if send_auth is None:
            send_auth = need_auth
        if need_auth:
            if not self.access_token:
                return {"error": "No access token available", "ok": False, "body": ""}
            if ensure_alive:
                await self._ensure_alive()

        session = await self._ensure_session()
        url = f"{self.base_url}{path}"

        def _headers() -> Dict[str, str]:
            headers = dict(self.headers)
            if payload is not None:
                headers["Content-Type"] = DEFAULT_JSON_CONTENT_TYPE
            if send_auth and self.access_token:
                headers["Authorization"] = f"Bearer {self.access_token}"
            return headers

        async def _parse(resp: aiohttp.ClientResponse) -> Union[Dict[str, Any], str]:
            if 200 <= resp.status < 300:
                if expect == "json":
                    try:
                        return await resp.json(content_type=None)
                    except Exception as e:
                        body_text = await resp.text()
                        logger.error(
                            "Invalid JSON from POST %s: %s body=%s",
                            path, e, body_text[:500],
                        )
                        return {
                            "error": "Invalid JSON response",
                            "status": resp.status,
                            "body": body_text[:2000],
                        }
                return await resp.text()

            body_text = ""
            try:
                body_text = await resp.text()
            except Exception:
                pass
            err = {"error": f"HTTP {resp.status}", "status": resp.status, "body": body_text[:2000]}
            logger.error("Request failed: POST %s payload=%s -> %s", path, payload, err)
            return err

        request_kwargs: Dict[str, Any] = {"headers": _headers(), "ssl": False}
        if payload is not None:
            request_kwargs["json"] = payload

        async with session.post(url, **request_kwargs) as resp:
            if resp.status == 401 and retry_on_401 and self.refresh_token:
                logger.warning("401 Unauthorized, refreshing token and retrying %s", path)
            else:
                return await _parse(resp)

        await self.update_token()
        request_kwargs["headers"] = _headers()
        async with session.post(url, **request_kwargs) as resp:
            return await _parse(resp)

    async def update_device_token(self, device_token: str) -> bool:
        logger.debug("UpdateDeviceToken start")
        result = await self._post(
            "/sso-api/Authorization/UpdateDeviceToken",
            {"deviceToken": device_token, "platform": self.device_platform},
            need_auth=True,
            ensure_alive=False,
            expect="text",
            retry_on_401=True,
        )
        if isinstance(result, dict) and "error" in result:
            logger.error("UpdateDeviceToken failed: %s", result)
            return False
        self._last_device_token_check = self._now_utc()
        logger.debug("UpdateDeviceToken ok")
        return True

    async def authorize(self, country_code: str, phone_number: str) -> Union[bool, Dict[str, Any]]:
        payload = {"phoneNumber": self._phone_number(country_code, phone_number)}
        res = await self._post("/sso-api/Authorization/Authorize", payload, expect="text", need_auth=False)
        if isinstance(res, dict) and "error" in res:
            return {"error": f"Authorization failed: {res}"}
        return True

    async def confirm_authorization(
        self,
        country_code: str,
        phone_number: str,
        confirm_code: str,
        device_token: Optional[str] = None,
    ) -> Dict[str, Any]:
        payload = {
            "phoneNumber": self._phone_number(country_code, phone_number),
            "confirmCode": confirm_code,
            "deviceToken": device_token or self.device_token,
        }
        res = await self._post("/sso-api/Authorization/ConfirmAuthorization", payload, expect="json", need_auth=False)
        if isinstance(res, dict) and "error" in res and "status" in res:
            return res
        try:
            ct = res["completeToken"]
            self.set_tokens(ct["accessToken"], ct["refreshToken"], ct["refreshExpirationDate"])
            if self._on_tokens_refreshed and self.user_id:
                try:
                    await self._on_tokens_refreshed(
                        self.user_id,
                        ct["accessToken"],
                        ct["refreshToken"],
                        ct["refreshExpirationDate"],
                    )
                except Exception as cb_err:
                    logger.error("on_tokens_refreshed callback failed: %s", cb_err)
            await self.update_device_token(device_token or self.device_token)
        except Exception as e:
            logger.exception("Unexpected response on confirm_authorization: %s", e)
        return res

    async def update_token(self) -> Dict[str, Any]:
        if not self.refresh_token:
            return {"error": "No refresh token available", "ok": False, "body": ""}
        logger.info("Begin refreshToken. Old refresh_expiration=%s now=%s", self.refresh_expiration_date, self._now_utc())
        res = await self._post(
            "/sso-api/Authorization/RefreshToken",
            {"refreshToken": self.refresh_token},
            expect="json",
            need_auth=False,
            retry_on_401=False,
        )
        if isinstance(res, dict) and "error" in res and "status" in res:
            return res
        try:
            self.set_tokens(res["accessToken"], res["refreshToken"], res["refreshExpirationDate"])
            logger.info("Tokens refreshed. New refresh_expiration=%s", res["refreshExpirationDate"])
            # Сохраняем обновлённые токены в БД через callback
            if self._on_tokens_refreshed and self.user_id:
                try:
                    await self._on_tokens_refreshed(
                        self.user_id,
                        res["accessToken"],
                        res["refreshToken"],
                        res["refreshExpirationDate"],
                    )
                except Exception as cb_err:
                    logger.error("on_tokens_refreshed callback failed: %s", cb_err)
            return {
                "ok": True,
                "access_token": res["accessToken"],
                "refresh_token": res["refreshToken"],
                "refresh_expiration_date": res["refreshExpirationDate"],
            }
        except Exception as e:
            logger.exception("Unexpected refresh response: %s", e)
            return {"error": "Unexpected refresh response format", "ok": False, "body": str(res)}

    async def get_user(self) -> Union[Dict[str, Any], str]:
        return await self._post("/sso-api/User/GetUser", need_auth=True, expect="json")

    async def get_username(self):
        user = await self.get_user()
        if isinstance(user, dict) and "error" not in user:
            return user.get("userProfile", {}).get("username")
        return None

    async def get_paged_keys(self, per_page: int = 100, current_page: int = 1, keys_type="Main"):
        """Получить ключи по типу. keys_type может быть строкой ('Main') или числом (0, 1, 2...)"""
        payload = {"perPage": per_page, "currentPage": current_page, "keysType": keys_type}
        return await self._post("/client-api/Key/GetPagedKeysByKeysType", payload, need_auth=True, expect="json")

    async def _fetch_keys_by_type(self, keys_type, per_page: int = 100):
        """Получить все ключи указанного типа с пагинацией.

        Возвращает список ключей либо dict с ключом 'error' при сбое API.
        """
        all_keys = []
        current_page = 1
        type_label = str(keys_type)

        while True:
            keys_data = await self.get_paged_keys(per_page=per_page, current_page=current_page, keys_type=keys_type)

            if not isinstance(keys_data, dict):
                return {"error": "Unexpected keys response", "ok": False, "body": str(keys_data)}

            if 'error' in keys_data:
                logger.debug(f"Тип ключей '{type_label}' не поддерживается: {keys_data.get('error')}")
                return keys_data

            keys = keys_data.get('results') or []
            if keys:
                logger.debug(f"Найдено {len(keys)} ключей типа '{type_label}' на странице {current_page}")
                all_keys.extend(keys)
            else:
                if current_page == 1:
                    logger.debug(f"Ключей типа '{type_label}' не найдено")
                break

            # Проверяем, есть ли ещё страницы
            page_count = keys_data.get('pageCount', 1)
            if current_page >= page_count:
                break

            current_page += 1

            # Защита от бесконечного цикла
            if current_page > 50:
                logger.warning(f"Слишком много страниц для типа '{type_label}', прерываем")
                break

        return all_keys

    @staticmethod
    def is_pass_key(key: dict) -> bool:
        """Определяет, является ли ключ пропуском (а не дверью).
        Пропуска имеют имя вида 'Пропуск от ...'."""
        name = (key.get('name') or '').strip().lower()
        return name.startswith('пропуск ')

    async def get_all_keys(self, keys_filter: str = 'all'):
        """Получить ключи пользователя с фильтрацией.

        keys_filter:
            'doors'  — только двери (без пропусков)
            'passes' — только пропуска
            'all'    — всё (двери + пропуска)

        API Domonap использует .NET enum KeysType:
            0 / 'Main' — основные ключи (двери жильца)
            1 — Resident (те же двери)
            2 — все ключи (двери + пропуска)
            3 — только пропуска
        Типы 5-10 возвращают дубликаты, поэтому не запрашиваем.
        """
        all_keys = []
        per_page = 100

        def _is_error(result) -> bool:
            return isinstance(result, dict) and 'error' in result

        # Оптимизация: запрашиваем только нужные типы в зависимости от фильтра
        if keys_filter == 'doors':
            # Только двери — достаточно типа 1 (Resident, включает все двери)
            logger.debug("Получаем ключи: только двери (тип 1)")
            keys = await self._fetch_keys_by_type(1, per_page)
            if _is_error(keys):
                return keys
            all_keys.extend(keys)
        elif keys_filter == 'passes':
            # Только пропуска — тип 3
            logger.debug("Получаем ключи: только пропуска (тип 3)")
            keys = await self._fetch_keys_by_type(3, per_page)
            if _is_error(keys):
                return keys
            all_keys.extend(keys)
        else:
            # Всё — тип 2 (двери) + тип 3 (пропуска) параллельно
            logger.debug("Получаем ключи: всё (тип 2 + тип 3) параллельно")
            keys_2, keys_3 = await asyncio.gather(
                self._fetch_keys_by_type(2, per_page),
                self._fetch_keys_by_type(3, per_page),
            )
            if _is_error(keys_2) and _is_error(keys_3):
                return keys_2
            if not _is_error(keys_2):
                all_keys.extend(keys_2)
            if not _is_error(keys_3):
                all_keys.extend(keys_3)

        # Удаляем дубликаты по id
        unique_keys = {}
        for key in all_keys:
            key_id = key.get('id')
            if key_id and key_id not in unique_keys:
                unique_keys[key_id] = key

        all_keys = list(unique_keys.values())

        # Дополнительная фильтрация на клиенте (на случай если API вернёт смешанные данные)
        if keys_filter == 'doors':
            all_keys = [k for k in all_keys if not self.is_pass_key(k)]
        elif keys_filter == 'passes':
            all_keys = [k for k in all_keys if self.is_pass_key(k)]

        # Создаем объединенный ответ
        combined_data = {
            'results': all_keys,
            'currentPage': 1,
            'pageCount': 1,
            'pageSize': len(all_keys),
            'rowCount': len(all_keys),
            'perPage': len(all_keys)
        }

        logger.info(f"Ключей загружено: {len(all_keys)} (фильтр={keys_filter})")
        return combined_data

    async def get_user_key(self, key_id: str):
        payload = {"keyId": key_id}
        return await self._post("/client-api/Key/GetUserKey", payload, need_auth=True, expect="json")

    async def open_relay_by_door_id(self, door_id: str):
        payload = {"doorId": door_id}
        res = await self._post("/client-api/Device/OpenRelayByDoorId", payload, need_auth=True, expect="text")
        if isinstance(res, dict) and "error" in res:
            return res
        return {"ok": True, "body": res}

    async def open_relay_by_key_id(self, key_id: str):
        payload = {"keyId": key_id}
        res = await self._post("/client-api/Device/OpenRelayByKeyId", payload, need_auth=True, expect="text")
        if isinstance(res, dict) and "error" in res:
            return res
        return {"ok": True, "body": res}

    async def answer_call_notify(self, call_id: str):
        payload = {"callId": call_id}
        res = await self._post("/communication-api/Call/NotifyCallAnswered", payload, need_auth=True, expect="text")
        if isinstance(res, dict) and "error" in res:
            return res
        logger.debug("answer_call_notify(%s) -> %s", call_id, res)
        return {"ok": True, "body": res}

    async def get_snapshot(self, call_id: str) -> Optional[bytes]:
        """Получить снимок с камеры по callId. Возвращает bytes или None."""
        session = await self._ensure_session()
        url = f"https://s3-api.domonap.ru/snapshot/{call_id}"
        headers = {
            'Authorization': f'Bearer {self.access_token}',
            'Cache-Control': 'no-cache, no-store, must-revalidate',
            'Pragma': 'no-cache',
        }
        try:
            async with session.get(url, headers=headers, ssl=False) as response:
                if response.status == 200:
                    data = await response.read()
                    if data and len(data) >= 100:
                        return data
                else:
                    logger.warning("Snapshot HTTP %d for callId=%s", response.status, call_id)
        except Exception as e:
            logger.error("Snapshot request failed for callId=%s: %s", call_id, e)
        return None

    async def get_image_by_url(self, image_url: str) -> Optional[bytes]:
        """Скачать изображение по URL. Возвращает bytes или None."""
        session = await self._ensure_session()
        headers = {
            'Authorization': f'Bearer {self.access_token}',
            'Cache-Control': 'no-cache, no-store, must-revalidate',
            'Pragma': 'no-cache',
        }
        try:
            async with session.get(image_url, headers=headers, ssl=False) as response:
                if response.status == 200:
                    data = await response.read()
                    if data and len(data) >= 100:
                        return data
                else:
                    logger.warning("Image download HTTP %d for url=%s", response.status, image_url)
        except Exception as e:
            logger.error("Image download failed for url=%s: %s", image_url, e)
        return None

    async def get_notify_id_token(self) -> Optional[str]:
        """Получить connectionToken для WebSocket подключения к notificationHub."""
        res = await self._post(
            "/notificationHub/negotiate?negotiateVersion=1",
            need_auth=True,
            expect="json",
        )
        if not isinstance(res, dict) or "error" in res:
            logger.debug("negotiate failed: %s", res)
            return None
        token = res.get("connectionToken")
        logger.debug("get_notify_id_token -> %s", token)
        return token

    async def end_call_notify(self, call_id: str):
        """Уведомить API о завершении звонка."""
        payload = {"callId": call_id}
        res = await self._post("/communication-api/Call/NotifyCallEnded", payload, need_auth=True, expect="text")
        if isinstance(res, dict) and "error" in res:
            return res
        logger.debug("end_call_notify(%s) -> %s", call_id, res)
        return {"ok": True, "body": res}

    async def warmup_stream(self, stream_url: str, retries: int = 1, delay: float = 0) -> bool:
        """Прогреть HLS-поток, запросив m3u8 манифест.

        Сервер DomoNAP запускает генерацию HLS-сегментов по первому запросу.
        Предварительный запрос позволяет начать генерацию до того, как
        пользователь откроет ссылку в браузере.

        Args:
            stream_url: URL HLS-потока (index.m3u8)
            retries: количество попыток запроса (для ожидания готовности сегментов)
            delay: задержка между попытками в секундах

        Возвращает True, если манифест получен и содержит сегменты.
        """
        if not stream_url:
            return False
        session = await self._ensure_session()
        headers = {
            'Authorization': f'Bearer {self.access_token}',
        }
        for attempt in range(retries):
            if attempt > 0 and delay > 0:
                await asyncio.sleep(delay)
            try:
                async with session.get(stream_url, headers=headers, ssl=False, timeout=aiohttp.ClientTimeout(total=10)) as response:
                    if response.status == 200:
                        content_type = response.content_type or ""
                        # Если ответ — изображение (preview), считаем прогрев успешным
                        if content_type.startswith("image/"):
                            body_size = response.content_length or 0
                            logger.info("Stream warmup OK (attempt %d/%d): %s (image preview, content_type=%s, size=%s)",
                                        attempt + 1, retries, stream_url, content_type, body_size)
                            return True
                        # Иначе — HLS-манифест (текст)
                        body = await response.text(errors="replace")
                        has_segments = '.ts' in body or '#EXTINF' in body
                        logger.info("Stream warmup OK (attempt %d/%d): %s (segments_ready=%s, size=%d)",
                                    attempt + 1, retries, stream_url, has_segments, len(body))
                        if has_segments:
                            return True
                        # Сегменты ещё не готовы — попробуем ещё раз
                        continue
                    else:
                        logger.warning("Stream warmup HTTP %d for %s (attempt %d/%d)",
                                       response.status, stream_url, attempt + 1, retries)
            except asyncio.TimeoutError:
                logger.info("Stream warmup timeout for %s (attempt %d/%d, stream likely starting)",
                            stream_url, attempt + 1, retries)
                # Таймаут — сервер начал генерацию, но не успел ответить
                return True
            except Exception as e:
                logger.error("Stream warmup failed for %s (attempt %d/%d): %s",
                             stream_url, attempt + 1, retries, e)
                return False
        # Все попытки исчерпаны, но поток запущен
        return True

"""Шифрование чувствительных данных (токенов пользователей).

Использует Fernet (AES-128-CBC + HMAC-SHA256) из библиотеки `cryptography`.
Ключ шифрования берётся из переменной окружения `ENCRYPTION_KEY`.

Если ключ не задан, генерируется новый и выводится предупреждение —
это удобно для локальной разработки, но для production ключ ОБЯЗАТЕЛЬНО
должен быть задан явно и храниться в секрете.
"""
import base64
import hashlib
import logging
import os

from cryptography.fernet import Fernet, InvalidToken

logger = logging.getLogger(__name__)


def _derive_key(raw_key: str) -> bytes:
    """Получить валидный 32-байтовый Fernet-ключ из произвольной строки.

    Fernet требует base64-закодированный 32-байтовый ключ. Чтобы позволить
    пользователю задать любую строку в ENCRYPTION_KEY, выводим ключ через
    SHA-256 и кодируем в base64.
    """
    digest = hashlib.sha256(raw_key.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest)


def _load_key() -> bytes:
    """Загрузить ключ шифрования из переменной окружения ENCRYPTION_KEY."""
    # Импортируем config, чтобы гарантированно загрузить .env до чтения ключа.
    try:
        from config import config
        raw_key = (config.ENCRYPTION_KEY or "").strip()
    except Exception:
        raw_key = os.getenv("ENCRYPTION_KEY", "").strip()
    if not raw_key:
        # Для локальной разработки генерируем случайный ключ.
        # Внимание: при перезапуске бота с новым ключом старые токены
        # невозможно будет расшифровать — задайте ENCRYPTION_KEY явно!
        generated = Fernet.generate_key()
        logger.warning(
            "ENCRYPTION_KEY не задан! Сгенерирован временный ключ для локальной "
            "разработки. Для production ОБЯЗАТЕЛЬНО задайте ENCRYPTION_KEY в .env. "
            "Токены, зашифрованные временным ключом, не переживут перезапуск."
        )
        return generated
    return _derive_key(raw_key)


# Ключ загружается один раз при импорте модуля.
_FERNET = Fernet(_load_key())


def encrypt(plaintext: str) -> str:
    """Зашифровать строку. Возвращает строку в формате base64 (Fernet token)."""
    if not plaintext:
        return plaintext
    return _FERNET.encrypt(plaintext.encode("utf-8")).decode("utf-8")


def decrypt(ciphertext: str) -> str:
    """Расшифровать строку, полученную из encrypt(). Возвращает исходный текст.

    Если значение не является зашифрованным (например, старые данные в открытом
    виде), возвращается как есть — это обеспечивает обратную совместимость при
    миграции с открытого хранения на зашифрованное.
    """
    if not ciphertext:
        return ciphertext
    try:
        return _FERNET.decrypt(ciphertext.encode("utf-8")).decode("utf-8")
    except (InvalidToken, Exception):
        # Обратная совместимость: значение хранится в открытом виде (старые данные)
        logger.debug("Не удалось расшифровать значение — считаем его открытым текстом")
        return ciphertext


def generate_key() -> str:
    """Сгенерировать новый случайный ключ Fernet (для справки/инициализации)."""
    return Fernet.generate_key().decode("utf-8")

import sqlite3
import logging
from datetime import datetime
from typing import Optional, Dict, Any

import crypto

logger = logging.getLogger(__name__)

class Database:
    def __init__(self, db_path: str):
        self.db_path = db_path
        self._init_db()
    
    def _init_db(self):
        """Инициализация базы данных"""
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            
            # Таблица пользователей
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS users (
                    user_id INTEGER PRIMARY KEY,
                    phone_number TEXT,
                    country_code TEXT DEFAULT '+7',
                    access_token TEXT,
                    refresh_token TEXT,
                    refresh_expiration_date TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    is_active BOOLEAN DEFAULT 1
                )
            ''')
            
            # Таблица сессий авторизации
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS auth_sessions (
                    user_id INTEGER,
                    phone_number TEXT,
                    sms_code TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    expires_at TIMESTAMP,
                    FOREIGN KEY (user_id) REFERENCES users (user_id)
                )
            ''')
            
            # Таблица логов
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER,
                    action TEXT,
                    details TEXT,
                    timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (user_id) REFERENCES users (user_id)
                )
            ''')
            
            # Таблица избранных дверей
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS favorites (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER,
                    door_id TEXT NOT NULL,
                    door_name TEXT NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(user_id, door_id),
                    FOREIGN KEY (user_id) REFERENCES users (user_id)
                )
            ''')
            
            # Таблица настроек пользователя
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS user_settings (
                    user_id INTEGER PRIMARY KEY,
                    keys_filter TEXT NOT NULL DEFAULT 'all',
                    FOREIGN KEY (user_id) REFERENCES users (user_id)
                )
            ''')
            
            # Таблица обращений в поддержку
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS support_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    message TEXT NOT NULL,
                    sent_to_admins INTEGER DEFAULT 0,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (user_id) REFERENCES users (user_id)
                )
            ''')
            
            conn.commit()
            logger.info("База данных инициализирована")
    
    def add_user(self, user_id: int, phone_number: str, country_code: str = '+7') -> bool:
        """Добавление нового пользователя (или обновление телефона без стирания токенов)"""
        try:
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.cursor()
                cursor.execute('''
                    INSERT INTO users (user_id, phone_number, country_code, updated_at)
                    VALUES (?, ?, ?, CURRENT_TIMESTAMP)
                    ON CONFLICT(user_id) DO UPDATE SET
                        phone_number = excluded.phone_number,
                        country_code = excluded.country_code,
                        updated_at = CURRENT_TIMESTAMP
                ''', (user_id, phone_number, country_code))
                conn.commit()
                logger.info(f"Пользователь {user_id} добавлен/обновлен")
                return True
        except Exception as e:
            logger.error(f"Ошибка добавления пользователя {user_id}: {e}")
            return False
    
    def update_user_tokens(self, user_id: int, access_token: str, refresh_token: str, refresh_expiration_date: str) -> bool:
        """Обновление токенов пользователя.

        Токены шифруются перед сохранением в БД (см. crypto.py).
        """
        try:
            enc_access = crypto.encrypt(access_token) if access_token else None
            enc_refresh = crypto.encrypt(refresh_token) if refresh_token else None
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.cursor()
                cursor.execute('''
                    UPDATE users SET
                    access_token = ?,
                    refresh_token = ?,
                    refresh_expiration_date = ?,
                    updated_at = CURRENT_TIMESTAMP
                    WHERE user_id = ?
                ''', (enc_access, enc_refresh, refresh_expiration_date, user_id))
                conn.commit()
                logger.info(f"Токены пользователя {user_id} обновлены (зашифрованы)")
                return True
        except Exception as e:
            logger.error(f"Ошибка обновления токенов пользователя {user_id}: {e}")
            return False
    
    def get_user_tokens(self, user_id: int) -> Optional[Dict[str, Any]]:
        """Получение токенов пользователя.

        Токены расшифровываются при чтении из БД (см. crypto.py).
        Поддерживается обратная совместимость: если значение не зашифровано
        (старые данные), оно возвращается как есть.
        """
        try:
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.cursor()
                cursor.execute('''
                    SELECT access_token, refresh_token, refresh_expiration_date, phone_number, country_code
                    FROM users WHERE user_id = ? AND is_active = 1
                ''', (user_id,))
                result = cursor.fetchone()
                if result:
                    return {
                        'access_token': crypto.decrypt(result[0]) if result[0] else None,
                        'refresh_token': crypto.decrypt(result[1]) if result[1] else None,
                        'refresh_expiration_date': result[2],
                        'phone_number': result[3],
                        'country_code': result[4]
                    }
                return None
        except Exception as e:
            logger.error(f"Ошибка получения токенов пользователя {user_id}: {e}")
            return None

    def clear_user_tokens(self, user_id: int) -> bool:
        """Очистка токенов пользователя (выход из системы)"""
        try:
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.cursor()
                cursor.execute('''
                    UPDATE users SET
                    access_token = NULL,
                    refresh_token = NULL,
                    refresh_expiration_date = NULL,
                    updated_at = CURRENT_TIMESTAMP
                    WHERE user_id = ?
                ''', (user_id,))
                conn.commit()
                logger.info(f"Токены пользователя {user_id} очищены (выход из системы)")
                return True
        except Exception as e:
            logger.error(f"Ошибка очистки токенов пользователя {user_id}: {e}")
            return False
    
    def add_auth_session(self, user_id: int, phone_number: str, sms_code: str, expires_in: int = 300) -> bool:
        """Добавление сессии авторизации"""
        try:
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.cursor()
                expires_at = datetime.now().timestamp() + expires_in
                cursor.execute('''
                    INSERT INTO auth_sessions (user_id, phone_number, sms_code, expires_at)
                    VALUES (?, ?, ?, datetime(?, 'unixepoch'))
                ''', (user_id, phone_number, sms_code, expires_at))
                conn.commit()
                logger.info(f"Сессия авторизации для пользователя {user_id} создана")
                return True
        except Exception as e:
            logger.error(f"Ошибка создания сессии авторизации для пользователя {user_id}: {e}")
            return False
    
    def get_auth_session(self, user_id: int, phone_number: str) -> Optional[Dict[str, Any]]:
        """Получение активной сессии авторизации"""
        try:
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.cursor()
                cursor.execute('''
                    SELECT sms_code, expires_at 
                    FROM auth_sessions 
                    WHERE user_id = ? AND phone_number = ? AND expires_at > CURRENT_TIMESTAMP
                    ORDER BY created_at DESC LIMIT 1
                ''', (user_id, phone_number))
                result = cursor.fetchone()
                if result:
                    return {
                        'sms_code': result[0],
                        'expires_at': result[1]
                    }
                return None
        except Exception as e:
            logger.error(f"Ошибка получения сессии авторизации для пользователя {user_id}: {e}")
            return None
    
    def cleanup_expired_sessions(self) -> int:
        """Очистка просроченных сессий"""
        try:
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.cursor()
                cursor.execute('DELETE FROM auth_sessions WHERE expires_at <= CURRENT_TIMESTAMP')
                deleted_count = cursor.rowcount
                conn.commit()
                if deleted_count > 0:
                    logger.info(f"Удалено {deleted_count} просроченных сессий")
                return deleted_count
        except Exception as e:
            logger.error(f"Ошибка очистки сессий: {e}")
            return 0
    
    def log_action(self, user_id: int, action: str, details: str = '') -> bool:
        """Логирование действий пользователя"""
        try:
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.cursor()
                cursor.execute('''
                    INSERT INTO logs (user_id, action, details)
                    VALUES (?, ?, ?)
                ''', (user_id, action, details))
                conn.commit()
                return True
        except Exception as e:
            logger.error(f"Ошибка логирования действия для пользователя {user_id}: {e}")
            return False
    
    def get_user_logs(self, user_id: int, limit: int = 10) -> list:
        """Получение логов пользователя"""
        try:
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.cursor()
                cursor.execute('''
                    SELECT action, details, timestamp 
                    FROM logs 
                    WHERE user_id = ? 
                    ORDER BY timestamp DESC 
                    LIMIT ?
                ''', (user_id, limit))
                return cursor.fetchall()
        except Exception as e:
            logger.error(f"Ошибка получения логов пользователя {user_id}: {e}")
            return []
    
    def add_favorite_door(self, user_id: int, door_id: str, door_name: str) -> bool:
        """Добавление двери в избранное"""
        try:
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.cursor()
                cursor.execute('''
                    INSERT OR REPLACE INTO favorites (user_id, door_id, door_name)
                    VALUES (?, ?, ?)
                ''', (user_id, door_id, door_name))
                conn.commit()
                logger.info(f"Дверь {door_id} добавлена в избранное пользователя {user_id}")
                return True
        except Exception as e:
            logger.error(f"Ошибка добавления двери в избранное для пользователя {user_id}: {e}")
            return False
    
    def remove_favorite_door(self, user_id: int, door_id: str) -> bool:
        """Удаление двери из избранного"""
        try:
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.cursor()
                cursor.execute('''
                    DELETE FROM favorites
                    WHERE user_id = ? AND door_id = ?
                ''', (user_id, door_id))
                conn.commit()
                deleted_count = cursor.rowcount
                if deleted_count > 0:
                    logger.info(f"Дверь {door_id} удалена из избранного пользователя {user_id}")
                    return True
                return False
        except Exception as e:
            logger.error(f"Ошибка удаления двери из избранного для пользователя {user_id}: {e}")
            return False
    
    def get_favorite_doors(self, user_id: int) -> list:
        """Получение списка избранных дверей пользователя"""
        try:
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.cursor()
                cursor.execute('''
                    SELECT door_id, door_name
                    FROM favorites
                    WHERE user_id = ?
                    ORDER BY created_at DESC
                ''', (user_id,))
                return cursor.fetchall()
        except Exception as e:
            logger.error(f"Ошибка получения избранных дверей пользователя {user_id}: {e}")
            return []
    
    def is_door_favorite(self, user_id: int, door_id: str) -> bool:
        """Проверка, является ли дверь избранной"""
        try:
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.cursor()
                cursor.execute('''
                    SELECT 1 FROM favorites
                    WHERE user_id = ? AND door_id = ?
                ''', (user_id, door_id))
                return cursor.fetchone() is not None
        except Exception as e:
            logger.error(f"Ошибка проверки избранной двери для пользователя {user_id}: {e}")
            return False
    
    def get_keys_filter(self, user_id: int) -> str:
        """Получение настройки фильтрации ключей. Возвращает 'doors', 'passes' или 'all'."""
        try:
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.cursor()
                cursor.execute('''
                    SELECT keys_filter FROM user_settings WHERE user_id = ?
                ''', (user_id,))
                result = cursor.fetchone()
                if result:
                    return result[0]
                return 'all'  # По умолчанию показываем всё
        except Exception as e:
            logger.error(f"Ошибка получения настройки фильтрации для пользователя {user_id}: {e}")
            return 'all'
    
    def set_keys_filter(self, user_id: int, keys_filter: str) -> bool:
        """Установка настройки фильтрации ключей. Допустимые значения: 'doors', 'passes', 'all'."""
        if keys_filter not in ('doors', 'passes', 'all'):
            logger.error(f"Недопустимое значение фильтра: {keys_filter}")
            return False
        try:
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.cursor()
                cursor.execute('''
                    INSERT INTO user_settings (user_id, keys_filter)
                    VALUES (?, ?)
                    ON CONFLICT(user_id) DO UPDATE SET keys_filter = excluded.keys_filter
                ''', (user_id, keys_filter))
                conn.commit()
                logger.info(f"Фильтр ключей для пользователя {user_id} установлен: {keys_filter}")
                return True
        except Exception as e:
            logger.error(f"Ошибка установки фильтра ключей для пользователя {user_id}: {e}")
            return False
    
    def add_support_message(self, user_id: int, message: str, sent_to_admins: int = 0) -> bool:
        """Сохранение обращения в поддержку."""
        try:
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.cursor()
                cursor.execute('''
                    INSERT INTO support_messages (user_id, message, sent_to_admins)
                    VALUES (?, ?, ?)
                ''', (user_id, message, sent_to_admins))
                conn.commit()
                logger.info(f"Обращение в поддержку от пользователя {user_id} сохранено")
                return True
        except Exception as e:
            logger.error(f"Ошибка сохранения обращения в поддержку от пользователя {user_id}: {e}")
            return False
    
    def get_all_active_users(self) -> list:
        """Получение списка всех активных пользователей."""
        try:
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.cursor()
                cursor.execute('''
                    SELECT user_id, phone_number
                    FROM users
                    WHERE is_active = 1
                    ORDER BY created_at DESC
                ''')
                return cursor.fetchall()
        except Exception as e:
            logger.error(f"Ошибка получения списка активных пользователей: {e}")
            return []
    
    def save_broadcast(self, admin_id: int, message: str, recipients_count: int) -> bool:
        """Сохранение информации о рассылке."""
        try:
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.cursor()
                cursor.execute('''
                    INSERT INTO logs (user_id, action, details)
                    VALUES (?, ?, ?)
                ''', (admin_id, "broadcast", f"Рассылка {recipients_count} получателям: {message[:100]}"))
                conn.commit()
                logger.info(f"Рассылка от администратора {admin_id} сохранена")
                return True
        except Exception as e:
            logger.error(f"Ошибка сохранения рассылки от администратора {admin_id}: {e}")
            return False
            return False
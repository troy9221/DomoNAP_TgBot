import os
from dotenv import load_dotenv

load_dotenv()

class Config:
    # Токен бота из переменных окружения
    BOT_TOKEN = os.getenv('BOT_TOKEN', '')
    
    # Настройки API домофона
    DOMONAP_BASE_URL = os.getenv('DOMONAP_BASE_URL', 'https://api.domonap.ru')
    DOMONAP_DEVICE_TOKEN = os.getenv('DOMONAP_DEVICE_TOKEN', 'telegram-bot')
    
    # Настройки базы данных
    DATABASE_PATH = os.getenv('DATABASE_PATH', 'domonap_bot.db')

    # Ключ шифрования токенов пользователей (Fernet).
    # Для генерации выполните: python -c "from crypto import generate_key; print(generate_key())"
    # либо задайте любую строку-секрет. ОБЯЗАТЕЛЕН для production.
    ENCRYPTION_KEY = os.getenv('ENCRYPTION_KEY', '')

    # Настройки логирования
    LOG_LEVEL = os.getenv('LOG_LEVEL', 'INFO')
    LOG_FILE = os.getenv('LOG_FILE', 'bot.log')
    
    # Настройки авторизации
    SMS_CODE_TIMEOUT = int(os.getenv('SMS_CODE_TIMEOUT', '300'))  # 5 минут
    MAX_LOGIN_ATTEMPTS = int(os.getenv('MAX_LOGIN_ATTEMPTS', '3'))
    
    # Настройки бота
    ADMIN_IDS = [int(x.strip()) for x in os.getenv('ADMIN_IDS', '').split(',') if x.strip()]
    
    @classmethod
    def validate(cls):
        """Проверка обязательных настроек"""
        if not cls.BOT_TOKEN:
            raise ValueError("BOT_TOKEN не установлен в переменных окружения")
        
        if not cls.ADMIN_IDS:
            print("Предупреждение: ADMIN_IDS не установлен, бот будет доступен всем")

# Создаем экземпляр конфигурации
config = Config()
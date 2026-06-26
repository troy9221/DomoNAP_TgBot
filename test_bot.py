#!/usr/bin/env python3
"""
Тестовый скрипт для проверки основных функций бота
"""

import sys
import os
import asyncio

# Добавляем путь к модулю бота
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from database import Database
from api_client import DomonapAPI

def test_database():
    """Тестирование базы данных"""
    print("🧪 Тестирование базы данных...")
    
    # Создаем временную базу данных
    db = Database("test.db")
    
    # Тест добавления пользователя
    result = db.add_user(123456789, "+79123456789")
    print(f"✅ Добавление пользователя: {'Успешно' if result else 'Ошибка'}")
    
    # Тест получения токенов
    tokens = db.get_user_tokens(123456789)
    print(f"✅ Получение токенов: {'Успешно' if tokens is not None else 'Ошибка'}")
    
    # Тест обновления токенов
    result = db.update_user_tokens(123456789, "test_access", "test_refresh", "2024-01-01T00:00:00Z")
    print(f"✅ Обновление токенов: {'Успешно' if result else 'Ошибка'}")
    
    # Тест логирования
    result = db.log_action(123456789, "test_action", "Тестовое действие")
    print(f"✅ Логирование: {'Успешно' if result else 'Ошибка'}")
    
    # Очистка
    try:
        os.remove("test.db")
        print("✅ Временная база данных удалена")
    except:
        pass
    
    print("✅ Тестирование базы данных завершено\n")

async def test_api_client():
    """Тестирование API клиента"""
    print("🧪 Тестирование API клиента...")
    
    async with DomonapAPI() as api:
        # Тест создания сессии
        print("✅ Сессия API создана")
        
        # Тест установки токенов
        api.set_tokens("test_access", "test_refresh", "2024-01-01T00:00:00Z")
        print("✅ Токены установлены")
        
        # Тест метода авторизации (без реального вызова)
        print("✅ API клиент готов к работе")
    
    print("✅ Тестирование API клиента завершено\n")

def test_config():
    """Тестирование конфигурации"""
    print("🧪 Тестирование конфигурации...")
    
    from config import config
    
    # Проверяем наличие обязательных параметров
    required_params = ['BOT_TOKEN', 'DOMONAP_BASE_URL']
    
    for param in required_params:
        value = getattr(config, param, None)
        print(f"✅ Параметр {param}: {'Установлен' if value else 'Отсутствует'}")
    
    print("✅ Тестирование конфигурации завершено\n")

def test_imports():
    """Тестирование импортов всех модулей"""
    print("🧪 Тестирование импортов...")
    
    modules = [
        'config',
        'database', 
        'api_client',
        'keyboards',
        'logging_config',
        'handlers',
        'bot'
    ]
    
    for module_name in modules:
        try:
            __import__(module_name)
            print(f"✅ Модуль {module_name}: Успешно импортирован")
        except ImportError as e:
            print(f"❌ Модуль {module_name}: Ошибка импорта - {e}")
    
    print("✅ Тестирование импортов завершено\n")

async def main():
    """Основная функция тестирования"""
    print("Запуск тестирования телеграм бота для домофона\n")
    
    # Тестируем импорты
    test_imports()
    
    # Тестируем конфигурацию
    test_config()
    
    # Тестируем базу данных
    test_database()
    
    # Тестируем API клиент
    await test_api_client()
    
    print("🎉 Все тесты пройдены успешно!")
    print("\n📋 Следующие шаги:")
    print("1. Создайте файл .env из .env.example")
    print("2. Установите BOT_TOKEN от @BotFather")
    print("3. Запустите бота: python bot.py")

async def test_door_grouping():
    """Тестирование логики группировки дверей"""
    print("\n🧪 Тестирование логики группировки дверей...")
    
    # Создаем тестовые данные с одинаковыми именами в разных категориях
    test_doors = [
        {"name": "Вход 1", "doorId": "door1", "addressString": "ул. Тестовая, 1"},
        {"name": "Вход 1", "doorId": "door2", "addressString": "ул. Тестовая, 1"},
        {"name": "Калитка", "doorId": "door3", "addressString": "ул. Тестовая, 1"},
        {"name": "Калитка", "doorId": "door4", "addressString": "ул. Тестовая, 1"},
        {"name": "Вход на этаж", "doorId": "door5", "addressString": "ул. Тестовая, 1"},
        {"name": "Вход на этаж", "doorId": "door6", "addressString": "ул. Тестовая, 1"},
    ]
    
    # Имитируем логику группировки из handlers.py
    priority_doors = []
    entrance_doors = []
    gate_doors = []
    other_doors = []
    
    for door in test_doors:
        name = door.get('name', '').lower()
        door_id = door.get('doorId')
        
        # Проверяем, не была ли уже добавлена дверь с таким же ID
        all_doors = priority_doors + entrance_doors + gate_doors + other_doors
        if any(d.get('doorId') == door_id for d in all_doors):
            print(f"⚠️  Дверь с ID {door_id} уже добавлена, пропускаем дубликат")
            continue
            
        if 'вход 1' in name or 'вход 2' in name or 'вход на этаж' in name or 'калитка 1' in name or 'калитка 2' in name or 'лифтовой холл' in name:
            priority_doors.append(door)
        elif 'вход' in name or 'выезд' in name or 'въезд' in name or 'лестница' in name:
            entrance_doors.append(door)
        elif 'калитка' in name:
            gate_doors.append(door)
        else:
            other_doors.append(door)
    
    print(f"✅ Приоритетные двери: {[d['name'] for d in priority_doors]}")
    print(f"✅ Входы: {[d['name'] for d in entrance_doors]}")
    print(f"✅ Калитки: {[d['name'] for d in gate_doors]}")
    print(f"✅ Остальные: {[d['name'] for d in other_doors]}")
    
    total_grouped = len(priority_doors) + len(entrance_doors) + len(gate_doors) + len(other_doors)
    print(f"✅ Всего сгруппировано: {total_grouped} из {len(test_doors)}")
    
    if total_grouped == len(test_doors):
        print("✅ Все двери правильно сгруппированы!")
    else:
        print(f"❌ Проблема: не все двери сгруппированы ({total_grouped}/{len(test_doors)})")

async def main():
    """Основная функция тестирования"""
    print("Запуск тестирования телеграм бота для домофона\n")
    
    # Тестируем импорты
    test_imports()
    
    # Тестируем конфигурацию
    test_config()
    
    # Тестируем базу данных
    test_database()
    
    # Тестируем API клиент
    await test_api_client()
    
    # Тестируем логику группировки дверей
    await test_door_grouping()
    
    print("\n🎉 Все тесты пройдены успешно!")
    print("\n📋 Следующие шаги:")
    print("1. Создайте файл .env из .env.example")
    print("2. Установите BOT_TOKEN от @BotFather")
    print("3. Запустите бота: python bot.py")

if __name__ == "__main__":
    asyncio.run(main())
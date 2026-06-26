#!/bin/bash

echo "========================================"
echo "Настройка телеграм бота для домофона"
echo "========================================"

echo
echo "1. Проверка Python..."
python3 --version
if [ $? -ne 0 ]; then
    echo "Ошибка: Python3 не установлен или не найден"
    exit 1
fi

echo
echo "2. Создание виртуального окружения..."
if [ ! -d "venv" ]; then
    python3 -m venv venv
    echo "Виртуальное окружение создано"
else
    echo "Виртуальное окружение уже существует"
fi

echo
echo "3. Активация виртуального окружения..."
source venv/bin/activate

if [ $? -ne 0 ]; then
    echo "Ошибка активации виртуального окружения"
    exit 1
fi

echo
echo "4. Установка зависимостей..."
pip install -r requirements.txt

if [ $? -ne 0 ]; then
    echo "Ошибка установки зависимостей"
    exit 1
fi

echo
echo "5. Проверка конфигурации..."
if [ ! -f ".env" ]; then
    echo "Создание файла .env из примера..."
    cp .env.example .env
    echo
    echo "ВАЖНО: Отредактируйте файл .env и установите BOT_TOKEN"
    echo "Получите токен у @BotFather в Telegram"
    echo
    exit 0
fi

echo
echo "6. Проверка токена бота..."
if grep -q "BOT_TOKEN=your_bot_token_here" .env; then
    echo
    echo "ВАЖНО: Установите BOT_TOKEN в файле .env"
    echo "Получите токен у @BotFather в Telegram"
    echo
    exit 0
fi

echo
echo "7. Запуск тестов..."
python3 test_bot.py

if [ $? -ne 0 ]; then
    echo "Ошибка тестирования"
    exit 1
fi

echo
echo "========================================"
echo "Все готово! Запуск бота..."
echo "========================================"
echo
echo "Бот запущен. Для остановки нажмите Ctrl+C"
echo

python3 bot.py
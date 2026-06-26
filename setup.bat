@echo off
cd /d "%~dp0"

echo ========================================
echo Настройка телеграм бота для домофона
echo ========================================

echo.
echo 1. Проверка Python...
py --version
if %errorlevel% neq 0 (
    echo Ошибка: Python не установлен или не найден
    pause
    exit /b 1
)

echo.
echo 2. Создание виртуального окружения...
if not exist "venv" (
    py -m venv venv
    echo Виртуальное окружение создано
) else (
    echo Виртуальное окружение уже существует
)

echo.
echo 3. Активация виртуального окружения...
call venv\Scripts\activate.bat

if %errorlevel% neq 0 (
    echo Ошибка активации виртуального окружения
    pause
    exit /b 1
)

echo.
echo 4. Установка зависимостей...
pip install -r requirements.txt

if %errorlevel% neq 0 (
    echo Ошибка установки зависимостей
    pause
    exit /b 1
)

echo.
echo 5. Проверка конфигурации...
if not exist ".env" (
    echo Создание файла .env из примера...
    copy .env.example .env
    echo.
    echo ВАЖНО: Отредактируйте файл .env и установите BOT_TOKEN
    echo Получите токен у @BotFather в Telegram
    echo.
    pause
    exit /b 0
)

echo.
echo 6. Проверка токена бота...
for /f "tokens=2 delims==" %%i in ('findstr "BOT_TOKEN" .env') do set BOT_TOKEN_VALUE=%%i
if "%BOT_TOKEN_VALUE%"=="your_bot_token_here" (
    echo.
    echo ВАЖНО: Установите BOT_TOKEN в файле .env
    echo Получите токен у @BotFather в Telegram
    echo.
    pause
    exit /b 0
)

echo.
echo 7. Запуск тестов...
py test_bot.py

if %errorlevel% neq 0 (
    echo Ошибка тестирования
    pause
    exit /b 1
)

echo.
echo ========================================
echo Все готово! Запуск бота...
echo ========================================
echo.
echo Бот запущен. Для остановки нажмите Ctrl+C
echo.

py bot.py

pause
#!/usr/bin/env python3
"""Базовые тесты основных функций бота."""

import asyncio
import os
import sqlite3
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from api_client import DomonapAPI
from database import Database
import crypto


def test_database():
    """Тестирование базы данных"""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = os.path.join(tmp, "test.db")
        db = Database(db_path)

        assert db.add_user(123456789, "+79123456789") is True

        tokens = db.get_user_tokens(123456789)
        assert tokens is not None
        assert tokens.get("phone_number") == "+79123456789"
        assert tokens.get("access_token") is None

        assert db.update_user_tokens(
            123456789, "test_access", "test_refresh", "2024-01-01T00:00:00Z"
        ) is True

        tokens = db.get_user_tokens(123456789)
        assert tokens["access_token"] == "test_access"
        assert tokens["refresh_token"] == "test_refresh"

        # Токены в БД должны храниться в зашифрованном виде
        with sqlite3.connect(db_path) as conn:
            raw = conn.execute(
                "SELECT access_token FROM users WHERE user_id = ?",
                (123456789,),
            ).fetchone()[0]
        assert raw != "test_access"
        assert crypto.decrypt(raw) == "test_access"

        assert db.log_action(123456789, "test_action", "Тестовое действие") is True
        logs = db.get_user_logs(123456789)
        assert len(logs) >= 1
        assert logs[0][0] == "test_action"


def test_api_client():
    """Тестирование API клиента"""

    async def _run():
        async with DomonapAPI() as api:
            assert api._session is not None
            api.set_tokens("test_access", "test_refresh", "2024-01-01T00:00:00Z")
            assert api.access_token == "test_access"
            assert api.refresh_token == "test_refresh"
            assert "Authorization" not in api.headers

    asyncio.run(_run())


def test_config():
    """Тестирование конфигурации"""
    from config import config

    assert getattr(config, "DOMONAP_BASE_URL", None)
    assert hasattr(config, "BOT_TOKEN")
    assert hasattr(config, "ENCRYPTION_KEY")


def test_imports():
    """Тестирование импортов всех модулей"""
    modules = [
        "config",
        "database",
        "api_client",
        "keyboards",
        "logging_config",
        "handlers",
        "websocket_notifier",
        "crypto",
        "bot",
    ]
    for module_name in modules:
        __import__(module_name)


def test_door_grouping():
    """Тестирование логики группировки дверей"""
    test_doors = [
        {"name": "Вход 1", "doorId": "door1", "addressString": "ул. Тестовая, 1"},
        {"name": "Вход 1", "doorId": "door2", "addressString": "ул. Тестовая, 1"},
        {"name": "Калитка", "doorId": "door3", "addressString": "ул. Тестовая, 1"},
        {"name": "Калитка", "doorId": "door4", "addressString": "ул. Тестовая, 1"},
        {"name": "Вход на этаж", "doorId": "door5", "addressString": "ул. Тестовая, 1"},
        {"name": "Вход на этаж", "doorId": "door6", "addressString": "ул. Тестовая, 1"},
    ]

    priority_doors = []
    entrance_doors = []
    gate_doors = []
    other_doors = []

    for door in test_doors:
        name = door.get("name", "").lower()
        door_id = door.get("doorId")

        all_doors = priority_doors + entrance_doors + gate_doors + other_doors
        if any(d.get("doorId") == door_id for d in all_doors):
            continue

        if (
            "вход 1" in name
            or "вход 2" in name
            or "вход на этаж" in name
            or "калитка 1" in name
            or "калитка 2" in name
            or "лифтовой холл" in name
        ):
            priority_doors.append(door)
        elif "вход" in name or "выезд" in name or "въезд" in name or "лестница" in name:
            entrance_doors.append(door)
        elif "калитка" in name:
            gate_doors.append(door)
        else:
            other_doors.append(door)

    total_grouped = (
        len(priority_doors) + len(entrance_doors) + len(gate_doors) + len(other_doors)
    )
    assert total_grouped == len(test_doors)
    assert [d["name"] for d in priority_doors] == ["Вход 1", "Вход 1", "Вход на этаж", "Вход на этаж"]
    assert [d["name"] for d in gate_doors] == ["Калитка", "Калитка"]
    assert entrance_doors == []
    assert other_doors == []


def test_crypto_roundtrip():
    """Шифрование и расшифровка должны быть обратимы."""
    plaintext = "super-secret-token"
    encrypted = crypto.encrypt(plaintext)
    assert encrypted != plaintext
    assert crypto.decrypt(encrypted) == plaintext
    assert crypto.decrypt("") == ""
    assert crypto.decrypt("plain-legacy-value") == "plain-legacy-value"


def test_get_all_keys_propagates_api_error():
    """Ошибка API не должна маскироваться под пустой список ключей."""

    async def _run():
        api = DomonapAPI()

        async def fail_fetch(keys_type, per_page=100):
            return {"error": "HTTP 401", "status": 401, "body": "unauthorized"}

        api._fetch_keys_by_type = fail_fetch
        result = await api.get_all_keys("doors")
        assert isinstance(result, dict)
        assert "error" in result

        result_all = await api.get_all_keys("all")
        assert isinstance(result_all, dict)
        assert "error" in result_all

        async def empty_fetch(keys_type, per_page=100):
            return []

        api._fetch_keys_by_type = empty_fetch
        empty = await api.get_all_keys("doors")
        assert empty.get("results") == []
        assert "error" not in empty

    asyncio.run(_run())


def test_pass_key_detection():
    assert DomonapAPI.is_pass_key({"name": "Пропуск от калитки"}) is True
    assert DomonapAPI.is_pass_key({"name": "Вход 1"}) is False
    assert DomonapAPI.is_pass_key({"name": None}) is False


def test_phone_number_payload():
    payload = DomonapAPI._phone_number("7", "9123456789")
    assert payload == {"countryCode": 7, "number": 9123456789}


async def main():
    """Запуск тестов как скрипта (без pytest)."""
    test_imports()
    test_config()
    test_database()
    test_api_client()
    test_door_grouping()
    test_crypto_roundtrip()
    test_get_all_keys_propagates_api_error()
    test_pass_key_detection()
    test_phone_number_payload()
    print("Все тесты пройдены успешно!")


if __name__ == "__main__":
    asyncio.run(main())

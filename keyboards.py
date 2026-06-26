from aiogram.types import ReplyKeyboardMarkup, KeyboardButton, InlineKeyboardMarkup, InlineKeyboardButton

# Основная клавиатура
def get_main_keyboard():
    keyboard = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="⭐ Избранное")],
            [KeyboardButton(text="🔑 Мои ключи")],
            [KeyboardButton(text="🚪 Открыть дверь")],
            [KeyboardButton(text="🏠 Мои адреса")],
            [KeyboardButton(text="📖 Справка")],
            [KeyboardButton(text="📩 Поддержка")],
            [KeyboardButton(text="⚙️ Настройки")]
        ],
        resize_keyboard=True
    )
    return keyboard

# Клавиатура для выбора двери
def get_doors_keyboard(doors: list):
    buttons = []
    for door in doors:
        buttons.append([InlineKeyboardButton(
            text=f"🚪 {door.get('name', 'Дверь')}",
            callback_data=f"open_door_{door.get('id')}"
        )])
    buttons.append([InlineKeyboardButton(
        text="🔙 Назад",
        callback_data="back_to_main"
    )])
    keyboard = InlineKeyboardMarkup(inline_keyboard=buttons)
    return keyboard

# Клавиатура для выбора ключа
def get_keys_keyboard(keys: list):
    buttons = []
    for key in keys:
        buttons.append([InlineKeyboardButton(
            text=f"🔑 {key.get('name', 'Ключ')}",
            callback_data=f"open_key_{key.get('id')}"
        )])
    buttons.append([InlineKeyboardButton(
        text="🔙 Назад",
        callback_data="back_to_main"
    )])
    keyboard = InlineKeyboardMarkup(inline_keyboard=buttons)
    return keyboard

# Клавиатура настроек
def get_settings_keyboard():
    buttons = [
        [InlineKeyboardButton(text="⭐ Управление избранным", callback_data="manage_favorites")],
        [InlineKeyboardButton(text="🔑 Фильтр ключей", callback_data="keys_filter_settings")],
        [InlineKeyboardButton(text="📱 Изменить телефон", callback_data="change_phone")],
        [InlineKeyboardButton(text="🔐 Переавторизоваться", callback_data="reauth")],
        [InlineKeyboardButton(text="🚪 Выйти", callback_data="logout")],
        [InlineKeyboardButton(text="📋 Диагностика", callback_data="view_logs")],
        [InlineKeyboardButton(text="🔙 Назад", callback_data="back_to_main")]
    ]
    keyboard = InlineKeyboardMarkup(inline_keyboard=buttons)
    return keyboard

# Клавиатура выбора фильтра ключей
def get_keys_filter_keyboard(current_filter: str = 'all'):
    """Клавиатура для выбора фильтра ключей. current_filter отмечается галочкой."""
    filter_labels = {
        'doors': '🚪 Только двери',
        'passes': '🎫 Только пропуска',
        'all': '📋 Всё',
    }
    buttons = []
    for key, label in filter_labels.items():
        mark = "✅ " if key == current_filter else ""
        buttons.append([InlineKeyboardButton(
            text=f"{mark}{label}",
            callback_data=f"set_keys_filter_{key}"
        )])
    buttons.append([InlineKeyboardButton(text="🔙 Назад", callback_data="back_to_settings")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)

# Клавиатура подтверждения
def get_confirmation_keyboard():
    buttons = [
        [
            InlineKeyboardButton(text="✅ Да", callback_data="confirm_yes"),
            InlineKeyboardButton(text="❌ Нет", callback_data="confirm_no")
        ]
    ]
    keyboard = InlineKeyboardMarkup(inline_keyboard=buttons)
    return keyboard

# Клавиатура для адресов
def get_addresses_keyboard(addresses: list):
    buttons = []
    for address in addresses:
        buttons.append([InlineKeyboardButton(
            text=f"🏠 {address.get('name', 'Адрес')}",
            callback_data=f"view_address_{address.get('id')}"
        )])
    buttons.append([InlineKeyboardButton(text="🔙 Назад", callback_data="back_to_main")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)

# Клавиатура администратора
def get_admin_keyboard():
    buttons = [
        [InlineKeyboardButton(text="📢 Рассылка сообщений", callback_data="admin_broadcast")],
        [InlineKeyboardButton(text="📊 Статистика", callback_data="admin_stats")],
        [InlineKeyboardButton(text="🔙 Назад", callback_data="back_to_main")]
    ]
    keyboard = InlineKeyboardMarkup(inline_keyboard=buttons)
    return keyboard

# Клавиатура подтверждения рассылки
def get_broadcast_confirmation_keyboard():
    buttons = [
        [InlineKeyboardButton(text="✅ Подтвердить рассылку", callback_data="confirm_broadcast")],
        [InlineKeyboardButton(text="❌ Отменить", callback_data="cancel_broadcast")]
    ]
    keyboard = InlineKeyboardMarkup(inline_keyboard=buttons)
    return keyboard

# Клавиатура для управления избранным
def get_favorites_management_keyboard():
    buttons = [
        [InlineKeyboardButton(text="➕ Добавить дверь в избранное", callback_data="add_favorite")],
        [InlineKeyboardButton(text="➖ Удалить дверь из избранного", callback_data="remove_favorite")],
        [InlineKeyboardButton(text="📋 Показать избранные двери", callback_data="show_favorites_list")],
        [InlineKeyboardButton(text="🔙 Назад", callback_data="back_to_settings")]
    ]
    keyboard = InlineKeyboardMarkup(inline_keyboard=buttons)
    return keyboard

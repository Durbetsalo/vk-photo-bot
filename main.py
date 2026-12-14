import io
import os
import datetime
import sqlite3
import requests
import vk_api
from vk_api import VkUpload
from vk_api.bot_longpoll import VkBotLongPoll, VkBotEventType
from vk_api.utils import get_random_id
from dotenv import load_dotenv

# === ЗАГРУЗКА НАСТРОЕК ИЗ .env ===
load_dotenv()
token = os.getenv("VK_TOKEN")
group_id = int(os.getenv("GROUP_ID"))

print(f"BOT ACTIVATED, IN MOMENT: {datetime.datetime.now()}")

# === ПОДКЛЮЧЕНИЕ К ВК ===
bot = vk_api.VkApi(token=token)
bot_api = bot.get_api()
upload = VkUpload(bot)
longpoll = VkBotLongPoll(bot, group_id)

# === БАЗА ДАННЫХ SQLITE ===
db = sqlite3.connect("photos.db")
cursor = db.cursor()
cursor.execute("""
    CREATE TABLE IF NOT EXISTS photos (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        tag TEXT,
        attachment TEXT
    )
""")
db.commit()

# Временное хранилище для фото без подписи: {user_id: [attachments]}
pending_photos = {}


# === ФУНКЦИИ РАБОТЫ С БД ===
def add_photos(user_id, tag, attachments):
    data = [(user_id, tag, att) for att in attachments]
    cursor.executemany(
        "INSERT INTO photos (user_id, tag, attachment) VALUES (?, ?, ?)",
        data
    )
    db.commit()

    cursor.execute(
        "SELECT COUNT(*) FROM photos WHERE user_id = ? AND tag = ?",
        (user_id, tag)
    )
    return cursor.fetchone()[0]


def get_photos_by_tag(user_id, tag):
    cursor.execute(
        "SELECT attachment FROM photos WHERE user_id = ? AND tag = ?",
        (user_id, tag)
    )
    return [row[0] for row in cursor.fetchall()]


def get_all_tags(user_id):
    cursor.execute(
        "SELECT tag, COUNT(*) FROM photos WHERE user_id = ? GROUP BY tag",
        (user_id,)
    )
    return cursor.fetchall()


def delete_tag(user_id, tag):
    cursor.execute(
        "DELETE FROM photos WHERE user_id = ? AND tag = ?",
        (user_id, tag)
    )
    db.commit()
    return cursor.rowcount


# === ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ ВК ===
def send_message(peer_id, text, attachment=None):
    params = {
        "peer_id": peer_id,
        "message": text,
        "random_id": get_random_id()
    }
    if attachment:
        params["attachment"] = attachment
    bot.method("messages.send", params)


def save_photo_attachment(photo_obj):
    try:
        if "sizes" in photo_obj and photo_obj["sizes"]:
            largest = max(photo_obj["sizes"], key=lambda s: s["width"] * s["height"])
            img_bytes = requests.get(largest["url"], timeout=15).content
            img_file = io.BytesIO(img_bytes)
            img_file.name = "photo.jpg"

            uploaded = upload.photo_messages(photos=img_file)[0]
            access_key = f"_{uploaded['access_key']}" if uploaded.get("access_key") else ""
            return f"photo{uploaded['owner_id']}_{uploaded['id']}{access_key}"
    except Exception as e:
        print(f"Перезаливка недоступна (используется прямая ссылка): {e}")

    access_key = f"_{photo_obj['access_key']}" if photo_obj.get("access_key") else ""
    return f"photo{photo_obj['owner_id']}_{photo_obj['id']}{access_key}"


# === ОСНОВНОЙ ЦИКЛ ===
for event in longpoll.listen():
    if event.type != VkBotEventType.MESSAGE_NEW:
        continue

    msg = event.object.get("message") or event.object
    user_id = msg["from_id"]
    peer_id = msg["peer_id"]
    raw_text = msg.get("text", "").strip()
    text_lower = raw_text.lower()
    command = text_lower.split()

    print(f"пользователь с ID: {user_id}, отправил сообщение: {raw_text}")

    # Проверяем, есть ли прикреплённые фото
    photos = [
        att["photo"] for att in msg.get("attachments", [])
        if att["type"] == "photo"
    ]

    # 1. Пользователь отправил фото
    if photos:
        saved = [save_photo_attachment(p) for p in photos]

        if text_lower:
            total = add_photos(user_id, text_lower, saved)
            send_message(peer_id, f"Сохранено под тегом «{text_lower}» (всего: {total}).")
        else:
            pending_photos[user_id] = pending_photos.get(user_id, []) + saved
            send_message(peer_id, "Фото получено. Напиши тег для сохранения (или /cancel):")
        continue

    # 2. Если бот ждёт тег для ранее отправленного фото
    if user_id in pending_photos:
        if text_lower in ("/cancel", "отмена"):
            del pending_photos[user_id]
            send_message(peer_id, "Сохранение отменено.")
            continue

        if not text_lower:
            send_message(peer_id, "Отправь текстовый тег или /cancel.")
            continue

        saved = pending_photos.pop(user_id)
        total = add_photos(user_id, text_lower, saved)
        send_message(peer_id, f"Сохранено под тегом «{text_lower}» (всего: {total}).")
        continue

    if not command:
        continue

    # 3. Команды и поиск по тегу
    if command[0] in ("/help", "помощь", "начать"):
        send_message(
            peer_id,
            "Команды бота:\n"
            "- Отправь фото с подписью — сохраню сразу под этим тегом\n"
            "- Отправь фото без текста — спрошу тег следующим сообщением\n"
            "- Напиши тег — выдам все фото по этому тегу\n"
            "- /tags — список всех тегов\n"
            "- /del <тег> — удалить тег"
        )
    elif command[0] in ("/tags", "теги"):
        tags = get_all_tags(user_id)
        if not tags:
            send_message(peer_id, "Сохранённых тегов пока нет.")
        else:
            result = "\n".join(f"{name} ({count} шт.)" for name, count in tags)
            send_message(peer_id, f"Твои теги:\n{result}")
    elif command[0] in ("/del", "удалить"):
        if len(command) < 2:
            send_message(peer_id, "Укажи тег, например: /del котики")
        else:
            target_tag = " ".join(command[1:])
            deleted = delete_tag(user_id, target_tag)
            if deleted:
                send_message(peer_id, f"Тег «{target_tag}» удалён.")
            else:
                send_message(peer_id, f"Тег «{target_tag}» не найден.")
    else:
        # Поиск фото по введённому тегу
        pics = get_photos_by_tag(user_id, text_lower)
        if pics:
            for i in range(0, len(pics), 10):
                chunk = ",".join(pics[i:i + 10])
                header = f"Фото по тегу «{text_lower}»:" if i == 0 else ""
                send_message(peer_id, header, attachment=chunk)
        else:
            send_message(peer_id, f"По тегу «{text_lower}» ничего не найдено. Напиши /help.")
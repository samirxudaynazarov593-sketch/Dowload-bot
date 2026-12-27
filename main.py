import os
import re
import time
import uuid
import shutil
import zipfile
import tempfile
import threading
import requests

import telebot
from flask import Flask, request

# =====================================
# CONFIGURATION
# =====================================

TOKEN = os.environ.get("BOT_TOKEN")

if not TOKEN:
    raise RuntimeError("BOT_TOKEN topilmadi!")

bot = telebot.TeleBot(TOKEN)
app = Flask(__name__)

MAX_ZIP_SIZE = 600 * 1024 * 1024
MAX_EXTRACT_SIZE = 1024 * 1024 * 1024
MAX_FILES = 20000
MAX_SEND_SIZE = 49 * 1024 * 1024

users = {}
processing = set()
user_locks = {}
global_lock = threading.Lock()


# =====================================
# USER LOCK
# =====================================

def get_lock(chat_id):
    with global_lock:
        if chat_id not in user_locks:
            user_locks[chat_id] = threading.Lock()

        return user_locks[chat_id]


# =====================================
# DELETE ASSEMBLY
# =====================================

def delete_user_assembly(chat_id):

    with global_lock:
        data = users.pop(chat_id, None)

    if data:
        shutil.rmtree(data["temp"], ignore_errors=True)
        return True

    return False


# =====================================
# DOWNLOAD ZIP
# =====================================

def download_zip(url, folder):

    if not url.startswith(("https://", "http://")):
        raise ValueError("Noto'g'ri URL!")

    path = os.path.join(folder, "archive.zip")

    with requests.get(
        url,
        stream=True,
        timeout=(20, 120)
    ) as response:

        response.raise_for_status()

        total = 0

        with open(path, "wb") as file:

            for chunk in response.iter_content(1024 * 1024):

                if not chunk:
                    continue

                total += len(chunk)

                if total > MAX_ZIP_SIZE:
                    raise ValueError("ZIP 600 MB limitdan katta!")

                file.write(chunk)

    if not zipfile.is_zipfile(path):
        raise ValueError("Bu haqiqiy ZIP arxiv emas!")

    return path


# =====================================
# EXTRACT ZIP
# =====================================

def extract_zip(zip_path, destination):

    total_size = 0
    file_count = 0

    with zipfile.ZipFile(zip_path) as archive:

        for item in archive.infolist():

            name = item.filename.replace("\\", "/")

            if name.startswith("/") or ".." in name.split("/"):
                continue

            if item.flag_bits & 1:
                raise ValueError("Parolli ZIP qo'llab-quvvatlanmaydi!")

            file_count += 1

            if file_count > MAX_FILES:
                raise ValueError("Fayllar soni juda ko'p!")

            if item.is_dir():
                continue

            total_size += item.file_size

            if total_size > MAX_EXTRACT_SIZE:
                raise ValueError("Ochilgan ZIP juda katta!")

            target = os.path.realpath(
                os.path.join(destination, name)
            )

            root = os.path.realpath(destination)

            if not target.startswith(root + os.sep):
                continue

            os.makedirs(
                os.path.dirname(target),
                exist_ok=True
            )

            with archive.open(item) as source:

                with open(target, "wb") as output:

                    shutil.copyfileobj(
                        source,
                        output,
                        1024 * 1024
                    )

    os.remove(zip_path)

    # Bitta asosiy papka bo'lsa ichiga kirish

    items = os.listdir(destination)

    if len(items) == 1:

        possible = os.path.join(destination, items[0])

        if os.path.isdir(possible):
            return possible

    return destination


# =====================================
# CREATE FOLDER BUTTONS
# =====================================

def create_keyboard(chat_id):

    data = users[chat_id]
    root = data["root"]

    keyboard = telebot.types.InlineKeyboardMarkup()

    mapping = {}

    for name in sorted(os.listdir(root)):

        path = os.path.join(root, name)

        if os.path.isdir(path):

            key = uuid.uuid4().hex[:12]

            mapping[key] = path

            keyboard.add(
                telebot.types.InlineKeyboardButton(
                    text="📁 " + name[:50],
                    callback_data="folder:" + key
                )
            )

    files = [
        name for name in os.listdir(root)
        if os.path.isfile(os.path.join(root, name))
    ]

    if files:

        key = uuid.uuid4().hex[:12]

        mapping[key] = root

        keyboard.add(
            telebot.types.InlineKeyboardButton(
                text="📄 Fayllar",
                callback_data="folder:" + key
            )
        )

    data["buttons"] = mapping

    return keyboard


# =====================================
# SEND FOLDER FILES
# =====================================

def send_folder(chat_id, folder):

    sent = 0
    failed = 0

    bot.send_message(
        chat_id,
        "📤 Fayllar yuborilmoqda..."
    )

    for current, dirs, files in os.walk(folder):

        dirs.sort()
        files.sort()

        for filename in files:

            path = os.path.join(current, filename)

            try:

                size = os.path.getsize(path)

                if size > MAX_SEND_SIZE:
                    failed += 1
                    continue

                with open(path, "rb") as file:

                    bot.send_document(
                        chat_id,
                        file,
                        timeout=180
                    )

                sent += 1

                time.sleep(0.6)

            except Exception as error:

                print("Send error:", error)
                failed += 1

    bot.send_message(
        chat_id,
        f"✅ Yuborildi: {sent} ta\n"
        f"❌ Yuborilmadi: {failed} ta"
    )


# =====================================
# START COMMAND
# =====================================

@bot.message_handler(commands=["start"])
def start(message):

    bot.send_message(
        message.chat.id,
        "👋 Minecraft Assembly Explorer\n\n"
        "📦 ZIP yuklab olish linkini yuboring.\n\n"
        "🗑 /delete — joriy сборкани o'chirish\n"
        "🧹 /deleteall — barcha сборкани o'chirish\n"
        "ℹ️ /help — yordam"
    )


# =====================================
# HELP COMMAND
# =====================================

@bot.message_handler(commands=["help"])
def help_command(message):

    bot.send_message(
        message.chat.id,
        "📚 BOT YORDAMI\n\n"
        "1. ZIP link yuboring.\n"
        "2. Bot ZIP arxivni ochadi.\n"
        "3. Kerakli papkani tanlang.\n"
        "4. Ichidagi barcha fayllar bittalab yuboriladi.\n\n"
        "/delete — joriy сборкани o'chirish\n"
        "/deleteall — barcha сборкани o'chirish"
    )


# =====================================
# DELETE COMMAND
# =====================================

@bot.message_handler(commands=["delete", "deleteall"])
def delete_command(message):

    chat_id = message.chat.id

    if chat_id in processing:

        bot.reply_to(
            message,
            "⏳ ZIP yuklanmoqda. Biroz kuting."
        )
        return

    deleted = delete_user_assembly(chat_id)

    if deleted:

        bot.reply_to(
            message,
            "🗑 сборка muvaffaqiyatli o'chirildi!"
        )

    else:

        bot.reply_to(
            message,
            "📂 O'chiriladigan сборка topilmadi."
        )


# =====================================
# RECEIVE ZIP LINK
# =====================================

@bot.message_handler(
    content_types=["text"],
    func=lambda m: not m.text.startswith("/")
)
def receive_link(message):

    chat_id = message.chat.id
    url = message.text.strip()

    if not url.startswith(("https://", "http://")):

        bot.reply_to(
            message,
            "❌ ZIP yuklab olish linkini yuboring."
        )
        return

    if chat_id in processing:

        bot.reply_to(
            message,
            "⏳ Oldingi ZIP hali yuklanmoqda."
        )
        return

    threading.Thread(
        target=process_zip,
        args=(chat_id, url),
        daemon=True
    ).start()


# =====================================
# PROCESS ZIP
# =====================================

def process_zip(chat_id, url):

    lock = get_lock(chat_id)

    if not lock.acquire(blocking=False):
        return

    temp = None

    processing.add(chat_id)

    try:

        bot.send_message(
            chat_id,
            "⏳ ZIP yuklanmoqda..."
        )

        temp = tempfile.mkdtemp(prefix="assembly_")

        archive = download_zip(url, temp)

        bot.send_message(
            chat_id,
            "📦 ZIP ochilmoqda..."
        )

        extracted = os.path.join(temp, "extracted")

        os.makedirs(extracted)

        root = extract_zip(
            archive,
            extracted
        )

        # Yangi сборка tayyor.
        # Endi eski сборкани o'chiramiz.

        old_data = users.get(chat_id)

        users[chat_id] = {
            "temp": temp,
            "root": root,
            "buttons": {}
        }

        keyboard = create_keyboard(chat_id)

        if old_data:
            shutil.rmtree(
                old_data["temp"],
                ignore_errors=True
            )

        bot.send_message(
            chat_id,
            "✅ ZIP muvaffaqiyatli ochildi!\n\n"
            "📂 Kerakli papkani tanlang:",
            reply_markup=keyboard
        )

        temp = None

    except Exception as error:

        print("ZIP ERROR:", error)

        bot.send_message(
            chat_id,
            "❌ Xatolik:\n" + str(error)[:500]
        )

    finally:

        if temp:
            shutil.rmtree(
                temp,
                ignore_errors=True
            )

        processing.discard(chat_id)

        lock.release()


# =====================================
# FOLDER BUTTON CALLBACK
# =====================================

@bot.callback_query_handler(
    func=lambda call: call.data.startswith("folder:")
)
def folder_callback(call):

    chat_id = call.message.chat.id

    data = users.get(chat_id)

    if not data:

        bot.answer_callback_query(
            call.id,
            "Сборка topilmadi!"
        )
        return

    key = call.data.split(":", 1)[1]

    folder = data["buttons"].get(key)

    if not folder or not os.path.isdir(folder):

        bot.answer_callback_query(
            call.id,
            "Papka topilmadi!"
        )
        return

    bot.answer_callback_query(
        call.id,
        "Yuborish boshlandi!"
    )

    threading.Thread(
        target=send_folder,
        args=(chat_id, folder),
        daemon=True
    ).start()


# =====================================
# FLASK WEB SERVER
# =====================================

@app.route("/")
def home():

    return "Minecraft Assembly Explorer ONLINE!"


@app.route("/webhook", methods=["POST"])
def webhook():

    secret = os.environ.get("WEBHOOK_SECRET", "")

    if secret and request.headers.get(
        "X-Telegram-Bot-Api-Secret-Token"
    ) != secret:
        return "Forbidden", 403

    try:

        update = telebot.types.Update.de_json(
            request.get_data().decode("utf-8")
        )

        bot.process_new_updates([update])

        return "OK"

    except Exception as error:

        print("Webhook error:", error)

        return "ERROR", 500


# =====================================
# START SERVER
# =====================================

def setup_webhook():

    base_url = os.environ.get("RENDER_EXTERNAL_URL")

    if base_url:

        secret = os.environ.get("WEBHOOK_SECRET", "")

        bot.set_webhook(
            url=base_url + "/webhook",
            secret_token=secret if secret else None
        )


if __name__ == "__main__":

    setup_webhook()

    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 10000))
    )

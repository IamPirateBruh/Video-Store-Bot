
import os
import re
import json
import time
import asyncio
import logging
import struct
import base64
from collections import defaultdict

from pyrogram import Client, filters, idle
from pyrogram.enums import ChatMemberStatus, ParseMode
from pyrogram.types import (
    InlineKeyboardMarkup,
    InlineKeyboardButton
)
from pyrogram.errors import (
    UserNotParticipant,
    FloodWait
)

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


# ============================================================
# CONFIGURATION
# ============================================================

BOT_TOKEN = os.environ["BOT_TOKEN"]
API_ID = int(os.environ["API_ID"])
API_HASH = os.environ["API_HASH"]

MAIN_CHANNEL_ID = int(os.environ["MAIN_CHANNEL_ID"])
BACKUP_CHANNEL_ID = int(os.environ["BACKUP_CHANNEL_ID"])

# A numeric channel ID (-100...) must be an int. Pyrogram treats numeric
# *strings* as phone numbers, so the channel could not be resolved
# ("Peer id invalid") unless it was already in the local peer cache.
_force_sub = os.environ["FORCE_SUB_CHANNEL"].strip()

FORCE_SUB_CHANNEL = (
    int(_force_sub)
    if re.fullmatch(r"-?\d+", _force_sub)
    else _force_sub
)

FORCE_SUB_URL = os.environ["FORCE_SUB_URL"]

# Delivered files are deleted from the user's chat after this long.
AUTO_DELETE_HOURS = 6
AUTO_DELETE_SECONDS = AUTO_DELETE_HOURS * 60 * 60

# Session file + pending deletions are stored here. Point DATA_DIR at a
# persistent volume (e.g. a Railway Volume) so they survive redeploys.
DATA_DIR = os.environ.get("DATA_DIR", ".")
os.makedirs(DATA_DIR, exist_ok=True)

PENDING_DELETES_FILE = os.path.join(DATA_DIR, "pending_deletes.json")

ADMIN_IDS = {
    int(x.strip())
    for x in os.environ["ADMIN_IDS"].split(",")
    if x.strip()
}

# Exactly 32 bytes represented by 64 hexadecimal characters.
ENCRYPTION_KEY = bytes.fromhex(os.environ["ENCRYPTION_KEY"])

if len(ENCRYPTION_KEY) != 32:
    raise ValueError("ENCRYPTION_KEY must be exactly 32 bytes.")

AES = AESGCM(ENCRYPTION_KEY)

AAD = b"telegram-file-store:v1"

BOT_USERNAME = None

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)

logger = logging.getLogger("FileStoreBot")


# ============================================================
# RUNTIME STATISTICS (NO DATABASE)
# ============================================================

stats = {
    "uploads": 0,
    "downloads": 0,
    "failed": 0
}

user_downloads = defaultdict(int)


# ============================================================
# PYROGRAM CLIENT
# ============================================================

# Pyrogram captures the current event loop when the Client is created.
# Create and set our own loop first, and run main() on this same loop below
# (asyncio.run() would start a different loop and handlers would never run).
loop = asyncio.new_event_loop()
asyncio.set_event_loop(loop)

app = Client(
    "file_store_bot",
    api_id=API_ID,
    api_hash=API_HASH,
    bot_token=BOT_TOKEN,
    workdir=DATA_DIR
)


# ============================================================
# ADMIN CHECK
# ============================================================

def is_admin(user_id):
    return user_id in ADMIN_IDS


# ============================================================
# AES-256-GCM ENCRYPTION
# ============================================================

def encrypt_file_ids(main_message_id, backup_message_id):

    # Two Telegram message IDs = 8 bytes.
    plaintext = struct.pack(
        ">II",
        main_message_id,
        backup_message_id
    )

    # Random 12-byte nonce.
    nonce = os.urandom(12)

    encrypted = AES.encrypt(
        nonce,
        plaintext,
        AAD
    )

    # Nonce + encrypted data + authentication tag.
    token_bytes = nonce + encrypted

    # URL-safe Base64 without padding.
    token = base64.urlsafe_b64encode(
        token_bytes
    ).decode().rstrip("=")

    if len(token) > 64:
        raise ValueError("Telegram deep-link payload exceeds 64 characters.")

    return token


# ============================================================
# AES-256-GCM DECRYPTION
# ============================================================

def decrypt_file_ids(token):

    if not re.fullmatch(r"[A-Za-z0-9_-]{48}", token):
        raise ValueError("Invalid file token.")

    padding = "=" * (-len(token) % 4)

    raw = base64.urlsafe_b64decode(
        token + padding
    )

    if len(raw) != 36:
        raise ValueError("Invalid encrypted data length.")

    nonce = raw[:12]
    encrypted = raw[12:]

    plaintext = AES.decrypt(
        nonce,
        encrypted,
        AAD
    )

    if len(plaintext) != 8:
        raise ValueError("Invalid decrypted data.")

    main_id, backup_id = struct.unpack(
        ">II",
        plaintext
    )

    if main_id <= 0 or backup_id <= 0:
        raise ValueError("Invalid message IDs.")

    return main_id, backup_id


# ============================================================
# FILE VALIDATION
# ============================================================

def get_file_name(message):

    if message.document:
        return message.document.file_name or ""

    if message.video:
        return message.video.file_name or ""

    return ""


def is_valid_file(message):

    filename = get_file_name(message)

    extension = os.path.splitext(filename)[1].lower()

    return extension in (".mp4", ".mkv")


# ============================================================
# FORCE SUBSCRIPTION
# ============================================================

async def check_subscription(user_id):

    try:

        member = await app.get_chat_member(
            FORCE_SUB_CHANNEL,
            user_id
        )

    except UserNotParticipant:
        return False

    except Exception as e:

        # Not a "user has not joined" answer. Usually a setup problem
        # (bot is not admin in the channel, wrong channel ID, ...).
        logger.error(
            "Subscription check failed (%s): %s",
            type(e).__name__,
            e
        )
        return False

    # Compare the enum itself. str(status) is "ChatMemberStatus.LEFT",
    # which contains the word "member" and would match everyone.
    if member.status in (
        ChatMemberStatus.OWNER,
        ChatMemberStatus.ADMINISTRATOR,
        ChatMemberStatus.MEMBER
    ):
        return True

    if member.status == ChatMemberStatus.RESTRICTED:
        return bool(getattr(member, "is_member", False))

    # LEFT, BANNED or anything else.
    return False


# ============================================================
# FORCE SUB BUTTONS
# ============================================================

def force_sub_keyboard(token):

    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                "Join Channel",
                url=FORCE_SUB_URL
            )
        ],
        [
            InlineKeyboardButton(
                "Try Again",
                callback_data=f"check_sub:{token}"
            )
        ]
    ])


async def request_subscription(message, token):

    await message.reply_text(
        "🔒 To access this file, please join our channel first.\n\n"
        "After joining, press the Try Again button.",
        reply_markup=force_sub_keyboard(token)
    )


# ============================================================
# AUTO-DELETE (delivered files are removed after AUTO_DELETE_HOURS)
# ============================================================

# "chat_id:message_id" -> unix time at which the message must be deleted.
pending_deletes = {}

delete_tasks = set()


def save_pending_deletes():

    try:

        temp_file = PENDING_DELETES_FILE + ".tmp"

        with open(temp_file, "w", encoding="utf-8") as f:
            json.dump(pending_deletes, f)

        os.replace(temp_file, PENDING_DELETES_FILE)

    except OSError as e:
        logger.error(f"Could not save pending deletions: {e}")


def load_pending_deletes():

    try:

        with open(PENDING_DELETES_FILE, encoding="utf-8") as f:
            data = json.load(f)

        return {str(k): float(v) for k, v in data.items()}

    except FileNotFoundError:
        return {}

    except (OSError, ValueError, AttributeError) as e:
        logger.error(f"Could not read pending deletions: {e}")
        return {}


async def delete_later(key, chat_id, message_id, delete_at):

    # On shutdown this task is cancelled here. The entry stays in the
    # file and is picked up again on the next start.
    await asyncio.sleep(max(0.0, delete_at - time.time()))

    for attempt in range(3):

        try:

            await app.delete_messages(chat_id, message_id)

            logger.info(
                f"Auto-deleted message {message_id} in chat {chat_id}"
            )

            break

        except FloodWait as e:
            await asyncio.sleep(e.value + 1)

        except Exception as e:

            logger.warning(
                f"Auto-delete attempt {attempt + 1} failed "
                f"for {key}: {e}"
            )

            await asyncio.sleep(5)

    pending_deletes.pop(key, None)
    save_pending_deletes()


def start_delete_task(key, chat_id, message_id, delete_at):

    task = asyncio.get_running_loop().create_task(
        delete_later(key, chat_id, message_id, delete_at)
    )

    # Keep a reference so the task is not garbage collected.
    delete_tasks.add(task)
    task.add_done_callback(delete_tasks.discard)


def schedule_delete(chat_id, message_id):

    delete_at = time.time() + AUTO_DELETE_SECONDS
    key = f"{chat_id}:{message_id}"

    pending_deletes[key] = delete_at
    save_pending_deletes()

    start_delete_task(key, chat_id, message_id, delete_at)


def restore_pending_deletes():

    restored = load_pending_deletes()

    for key, delete_at in restored.items():

        try:
            chat_id, message_id = (int(x) for x in key.split(":"))
        except ValueError:
            continue

        pending_deletes[key] = delete_at
        start_delete_task(key, chat_id, message_id, delete_at)

    if restored:
        logger.info(f"Restored {len(restored)} pending auto-deletions")


async def stop_delete_tasks():

    tasks = list(delete_tasks)

    for task in tasks:
        task.cancel()

    await asyncio.gather(*tasks, return_exceptions=True)


# ============================================================
# FILE DELIVERY
# ============================================================

def build_caption(filename):

    # Only the file name and the auto-delete notice. The original
    # caption of the stored message is replaced.
    name = (filename or "Video")[:500]

    return (
        f"🎬 {name}\n\n"
        f"⏳ This file will be deleted automatically in "
        f"{AUTO_DELETE_HOURS} hours. "
        "Please forward or save it before then."
    )


async def send_file_copy(user_id, channel_id, message_id):

    source = await app.get_messages(channel_id, message_id)

    if not source or source.empty or not (source.video or source.document):
        raise ValueError("Stored message is missing or has no file.")

    return await app.copy_message(
        chat_id=user_id,
        from_chat_id=channel_id,
        message_id=message_id,
        caption=build_caption(get_file_name(source)),
        # File names contain _ and * which would otherwise be formatting.
        parse_mode=ParseMode.DISABLED
    )


async def deliver_file(user_id, token):

    try:

        main_id, backup_id = decrypt_file_ids(token)

    except Exception:
        logger.warning("Invalid or modified file token.")
        stats["failed"] += 1

        await app.send_message(
            user_id,
            "❌ Invalid or expired file link."
        )
        return

    subscribed = await check_subscription(user_id)

    if not subscribed:

        await app.send_message(
            user_id,
            "🔒 Please join our channel to access this file.",
            reply_markup=force_sub_keyboard(token)
        )
        return

    sent = None

    # First attempt: Main Channel. Second attempt: Backup Channel.
    for label, channel_id, message_id in (
        ("Main", MAIN_CHANNEL_ID, main_id),
        ("Backup", BACKUP_CHANNEL_ID, backup_id)
    ):

        try:

            sent = await send_file_copy(
                user_id,
                channel_id,
                message_id
            )

            logger.info(
                f"Delivered from {label} Channel to {user_id}"
            )

            break

        except Exception as error:

            logger.warning(
                f"{label} Channel delivery failed: {error}"
            )

    if sent is None:

        logger.error(f"Delivery failed for {user_id}")

        stats["failed"] += 1

        await app.send_message(
            user_id,
            "❌ Sorry! This file is temporarily unavailable."
        )
        return

    stats["downloads"] += 1
    user_downloads[user_id] += 1

    schedule_delete(user_id, sent.id)


# ============================================================
# START COMMAND
# ============================================================

@app.on_message(filters.private & filters.command("start"))
async def start_command(client, message):

    user = message.from_user

    logger.info(
        "START COMMAND RECEIVED | User ID: %s",
        user.id if user else "Unknown"
    )

    if not user:
        return

    args = message.command

    # Deep link request.
    if len(args) > 1:

        token = args[1]

        if not re.fullmatch(r"[A-Za-z0-9_-]{48}", token):

            await message.reply_text(
                "❌ Invalid file link."
            )
            return

        if not await check_subscription(user.id):

            await request_subscription(
                message,
                token
            )
            return

        await deliver_file(
            user.id,
            token
        )

        return

    # Normal start.
    await message.reply_text(
        f"👋 Hello {user.first_name}!\n\n"
        "Welcome to our File Store Bot.\n\n"
        "Send a valid file link to receive your file."
    )


# ============================================================
# FORCE SUB RETRY CALLBACK
# ============================================================

@app.on_callback_query(filters.regex(r"^check_sub:"))
async def subscription_callback(client, query):

    token = query.data.split(":", 1)[1]

    await query.answer()

    if not await check_subscription(query.from_user.id):

        await query.message.reply_text(
            "❌ You haven't joined the channel yet.\n"
            "Please join and try again.",
            reply_markup=force_sub_keyboard(token)
        )

        return

    await query.message.reply_text(
        "✅ Subscription verified!\n"
        "Your file is being prepared..."
    )

    await deliver_file(
        query.from_user.id,
        token
    )


# ============================================================
# ADMIN FILE UPLOAD HANDLER
# ============================================================

@app.on_message(
    filters.private &
    (filters.video | filters.document)
)
async def upload_handler(client, message):

    user = message.from_user

    if not user:
        return

    # Admin authorization.
    if not is_admin(user.id):

        await message.reply_text(
            "⛔ You are not authorized to upload files."
        )
        return

    # Validate extension.
    if not is_valid_file(message):

        await message.reply_text(
            "❌ Unsupported file format.\n\n"
            "Only MP4 and MKV files are accepted."
        )
        return

    filename = get_file_name(message)

    status_message = await message.reply_text(
        "⏳ Uploading to Main Channel..."
    )

    main_message = None

    try:

        # Step 1: Main Channel.
        main_message = await client.copy_message(
            chat_id=MAIN_CHANNEL_ID,
            from_chat_id=message.chat.id,
            message_id=message.id
        )

        await status_message.edit_text(
            "✅ Main Channel upload complete.\n"
            "⏳ Uploading to Backup Channel..."
        )

        # Step 2: Backup Channel.
        backup_message = await client.copy_message(
            chat_id=BACKUP_CHANNEL_ID,
            from_chat_id=message.chat.id,
            message_id=message.id
        )

        # Step 3: Encrypt message IDs.
        token = encrypt_file_ids(
            main_message.id,
            backup_message.id
        )

        # Step 4: Generate deep link.
        file_link = (
            f"https://t.me/{BOT_USERNAME}?start={token}"
        )

        stats["uploads"] += 1

        await status_message.edit_text(
            "🎉 File uploaded successfully!\n\n"
            f"📁 File: {filename}\n\n"
            "🔐 Encrypted file link:\n"
            f"{file_link}\n\n"
            "📦 Main Channel: Stored\n"
            "💾 Backup Channel: Stored",
            disable_web_page_preview=True
        )

        logger.info(
            f"File uploaded: {filename} | "
            f"Main ID: {main_message.id} | "
            f"Backup ID: {backup_message.id}"
        )

    except Exception as e:

        logger.exception("Upload failed")

        # Remove partial Main Channel upload if possible.
        if main_message is not None:

            try:

                await client.delete_messages(
                    MAIN_CHANNEL_ID,
                    main_message.id
                )

            except Exception as cleanup_error:

                logger.error(
                    f"Partial upload cleanup failed: {cleanup_error}"
                )

        stats["failed"] += 1

        await status_message.edit_text(
            "❌ Upload failed.\n\n"
            f"Error: {str(e)[:500]}"
        )


# ============================================================
# ADMIN STATS
# ============================================================

@app.on_message(
    filters.private &
    filters.command("stats")
)
async def stats_command(client, message):

    if not message.from_user or not is_admin(message.from_user.id):
        return

    await message.reply_text(
        "📊 BOT STATISTICS\n\n"
        f"📤 Successful uploads: {stats['uploads']}\n"
        f"📥 Successful downloads: {stats['downloads']}\n"
        f"❌ Failed operations: {stats['failed']}\n"
        f"👥 Unique downloaders this session: {len(user_downloads)}\n\n"
        "ℹ️ Statistics reset when the bot restarts."
    )


# ============================================================
# HELP COMMAND
# ============================================================

@app.on_message(
    filters.private &
    filters.command("help")
)
async def help_command(client, message):

    text = (
        "📚 FILE STORE BOT HELP\n\n"
        "Users:\n"
        "• Open a valid file link to receive a file.\n"
        "• Join the required channel if prompted.\n\n"
        "Admins:\n"
        "• Send MP4 or MKV files to upload.\n"
        "• Use /stats to view session statistics."
    )

    await message.reply_text(text)


# ============================================================
# MAIN
# ============================================================

async def verify_channels():

    for label, chat_id in (
        ("Force-sub", FORCE_SUB_CHANNEL),
        ("Main", MAIN_CHANNEL_ID),
        ("Backup", BACKUP_CHANNEL_ID)
    ):

        try:

            chat = await app.get_chat(chat_id)

            logger.info(
                f"{label} channel OK: {chat.title} ({chat.id})"
            )

        except Exception as e:

            logger.error(
                f"{label} channel NOT reachable "
                f"({type(e).__name__}): {e}"
            )

    # The bot must be an admin of the force-sub channel to see members.
    try:

        me = await app.get_chat_member(FORCE_SUB_CHANNEL, "me")

        if me.status not in (
            ChatMemberStatus.ADMINISTRATOR,
            ChatMemberStatus.OWNER
        ):
            logger.error(
                "Bot is NOT an admin of the force-sub channel, "
                "so it cannot verify members."
            )

    except Exception as e:

        logger.error(
            "Could not check the bot's status in the force-sub channel "
            f"({type(e).__name__}): {e}"
        )


async def main():

    global BOT_USERNAME

    logger.info("Starting File Store Bot...")

    await app.start()

    me = await app.get_me()

    BOT_USERNAME = me.username

    logger.info(
        f"Bot started successfully: @{BOT_USERNAME}"
    )

    await verify_channels()

    restore_pending_deletes()

    logger.info("Database: Disabled")
    logger.info("Encryption: AES-256-GCM")
    logger.info("Storage: Telegram Main + Backup Channels")

    await idle()

    await stop_delete_tasks()

    await app.stop()

    logger.info("Bot stopped.")


if __name__ == "__main__":

    loop.run_until_complete(main())

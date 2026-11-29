
import os
import re
import asyncio
import logging
import struct
import base64
from collections import defaultdict

from pyrogram import Client, filters, idle
from pyrogram.types import (
    InlineKeyboardMarkup,
    InlineKeyboardButton
)
from pyrogram.errors import (
    UserNotParticipant,
    PeerIdInvalid,
    ChatAdminRequired,
    ChannelPrivate,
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

FORCE_SUB_CHANNEL = os.environ["FORCE_SUB_CHANNEL"]
FORCE_SUB_URL = os.environ["FORCE_SUB_URL"]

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
    bot_token=BOT_TOKEN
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

        status = str(member.status).lower()

        if any(
            role in status
            for role in (
                "owner",
                "creator",
                "administrator",
                "member"
            )
        ):
            return True

        if "restricted" in status:
            return bool(getattr(member, "is_member", False))

        return False

    except (UserNotParticipant, PeerIdInvalid):
        return False

    except Exception as e:
        logger.error(f"Subscription check failed: {e}")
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
# FILE DELIVERY
# ============================================================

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

    # First attempt: Main Channel.
    try:

        await app.copy_message(
            chat_id=user_id,
            from_chat_id=MAIN_CHANNEL_ID,
            message_id=main_id
        )

        stats["downloads"] += 1
        user_downloads[user_id] += 1

        logger.info(
            f"Delivered from Main Channel to {user_id}"
        )

        return

    except Exception as main_error:

        logger.warning(
            f"Main Channel delivery failed: {main_error}"
        )

    # Second attempt: Backup Channel.
    try:

        await app.copy_message(
            chat_id=user_id,
            from_chat_id=BACKUP_CHANNEL_ID,
            message_id=backup_id
        )

        stats["downloads"] += 1
        user_downloads[user_id] += 1

        logger.info(
            f"Delivered from Backup Channel to {user_id}"
        )

        return

    except Exception as backup_error:

        logger.error(
            f"Backup Channel delivery failed: {backup_error}"
        )

        stats["failed"] += 1

        await app.send_message(
            user_id,
            "❌ Sorry! This file is temporarily unavailable."
        )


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

async def main():

    global BOT_USERNAME

    logger.info("Starting File Store Bot...")

    await app.start()

    me = await app.get_me()

    BOT_USERNAME = me.username

    logger.info(
        f"Bot started successfully: @{BOT_USERNAME}"
    )

    logger.info("Database: Disabled")
    logger.info("Encryption: AES-256-GCM")
    logger.info("Storage: Telegram Main + Backup Channels")

    await idle()

    await app.stop()

    logger.info("Bot stopped.")


if __name__ == "__main__":

    loop.run_until_complete(main())

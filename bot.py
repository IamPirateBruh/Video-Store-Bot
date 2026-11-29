import asyncio
import logging
import re

from pyrogram import Client, filters, idle
from pyrogram.enums import ChatMemberStatus
from pyrogram.types import (
    InlineKeyboardMarkup,
    InlineKeyboardButton
)
from pyrogram.errors import RPCError

from config import (
    API_ID,
    API_HASH,
    BOT_TOKEN,
    MAIN_CHANNEL_ID,
    BACKUP_CHANNEL_ID,
    FORCE_SUB_CHANNEL,
    FORCE_SUB_URL,
    ADMIN_IDS
)

from database import (
    connect_database,
    close_database,
    save_file,
    get_file,
    delete_file,
    get_total_files,
    update_file
)

from storage import (
    get_video_info,
    upload_to_main,
    upload_to_backup,
    send_video_to_user,
    delete_video
)


# -------------------------
# LOGGING
# -------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s"
)

logger = logging.getLogger(__name__)


# -------------------------
# BOT CLIENT
# -------------------------

app = Client(
    "VideoStoreBot",
    api_id=API_ID,
    api_hash=API_HASH,
    bot_token=BOT_TOKEN
)


# -------------------------
# FILE ID VALIDATION
# -------------------------

def valid_file_id(file_id):

    return bool(
        re.fullmatch(
            r"[A-Za-z0-9_-]{16}",
            file_id
        )
    )


# -------------------------
# ADMIN CHECK
# -------------------------

def is_admin(user_id):

    return user_id in ADMIN_IDS


# -------------------------
# FORCE SUBSCRIPTION
# -------------------------

async def check_subscription(user_id):

    try:

        member = await app.get_chat_member(
            FORCE_SUB_CHANNEL,
            user_id
        )

        if member.status in (
            ChatMemberStatus.OWNER,
            ChatMemberStatus.ADMINISTRATOR,
            ChatMemberStatus.MEMBER
        ):
            return True

        if member.status == ChatMemberStatus.RESTRICTED:

            return bool(
                getattr(member, "is_member", False)
            )

        return False

    except RPCError as error:

        logger.error(
            "Subscription check failed: %s",
            error
        )

        return False


def force_sub_buttons(file_id):

    return InlineKeyboardMarkup([

        [
            InlineKeyboardButton(
                "📢 Join Channel",
                url=FORCE_SUB_URL
            )
        ],

        [
            InlineKeyboardButton(
                "🔄 Try Again",
                callback_data=f"retry:{file_id}"
            )
        ]

    ])


async def show_force_sub(message, file_id):

    await message.reply_text(

        "මෙම වීඩියෝව ලබාගැනීමට පෙර "
        "අපගේ නිල චැනලයට සම්බන්ධ වන්න.\n\n"
        "චැනලයට සම්බන්ධ වූ පසු Try Again ඔබන්න.",

        reply_markup=force_sub_buttons(file_id)

    )


# -------------------------
# GENERATE LINK
# -------------------------

async def generate_link(file_id):

    bot = await app.get_me()

    return (
        f"https://t.me/{bot.username}"
        f"?start={file_id}"
    )


# -------------------------
# START COMMAND
# -------------------------

@app.on_message(
    filters.private & filters.command("start")
)
async def start_handler(client, message):

    if len(message.command) < 2:

        if message.from_user and is_admin(
            message.from_user.id
        ):

            await message.reply_text(

                "ආයුබෝවන්! Video Store Bot වෙත සාදරයෙන් පිළිගනිමු.\n\n"

                "📤 වීඩියෝවක් උඩුගත කිරීමට එය මෙතැනට යවන්න.\n\n"

                "/stats - ගොනු සංඛ්‍යාලේඛන\n"
                "/repair FILE_ID - Backup නැවත සකස් කිරීම\n"
                "/delete FILE_ID - ගොනුව ඉවත් කිරීම"

            )

        else:

            await message.reply_text(

                "ආයුබෝවන්!\n\n"
                "වීඩියෝවක් ලබාගැනීමට ඔබට ලැබුණු "
                "වීඩියෝ සබැඳිය විවෘත කරන්න."

            )

        return

    file_id = message.command[1]

    if not valid_file_id(file_id):

        await message.reply_text(
            "වලංගු නොවන වීඩියෝ සබැඳියක්."
        )

        return

    file_data = await get_file(file_id)

    if not file_data:

        await message.reply_text(
            "මෙම වීඩියෝව සොයාගැනීමට නොහැකියි."
        )

        return

    user_id = message.from_user.id

    # Admins bypass force subscription.

    if not is_admin(user_id):

        subscribed = await check_subscription(
            user_id
        )

        if not subscribed:

            await show_force_sub(
                message,
                file_id
            )

            return

    success = await send_video_to_user(
        app,
        user_id,
        file_data
    )

    if not success:

        await message.reply_text(
            "කණගාටුයි. මේ මොහොතේ වීඩියෝව ලබාදීමට නොහැකියි."
        )


# -------------------------
# TRY AGAIN BUTTON
# -------------------------

@app.on_callback_query(
    filters.regex(
        r"^retry:([A-Za-z0-9_-]{16})$"
    )
)
async def retry_subscription(client, callback):

    user_id = callback.from_user.id

    file_id = callback.data.split(":", 1)[1]

    subscribed = await check_subscription(
        user_id
    )

    if not subscribed:

        await callback.answer(

            "ඔබ තවමත් චැනලයට සම්බන්ධ වී නැහැ.",

            show_alert=True

        )

        return

    file_data = await get_file(file_id)

    if not file_data:

        await callback.answer(
            "වීඩියෝව සොයාගැනීමට නොහැකියි.",
            show_alert=True
        )

        return

    await callback.answer(
        "සාමාජිකත්වය තහවුරු කළා!"
    )

    try:

        await callback.message.edit_text(
            "✅ සාමාජිකත්වය තහවුරු කළා. වීඩියෝව එවමින්..."
        )

    except RPCError:
        pass

    success = await send_video_to_user(
        app,
        user_id,
        file_data
    )

    if not success:

        await callback.message.reply_text(
            "වීඩියෝව ලබාදීමට නොහැකියි. පසුව නැවත උත්සාහ කරන්න."
        )


# -------------------------
# ADMIN VIDEO UPLOAD
# -------------------------

@app.on_message(
    filters.private & (
        filters.video | filters.document
    )
)
async def upload_handler(client, message):

    if not message.from_user:
        return

    user_id = message.from_user.id

    if not is_admin(user_id):

        await message.reply_text(
            "⛔ වීඩියෝ උඩුගත කිරීමට ඔබට අවසර නැහැ."
        )

        return

    video_info = get_video_info(message)

    if not video_info:

        await message.reply_text(
            "❌ අවසර ඇත්තේ .mp4 සහ .mkv වීඩියෝ සඳහා පමණයි."
        )

        return

    file_name = video_info["file_name"]

    status = await message.reply_text(

        f"📥 වීඩියෝව ලැබුණා!\n\n"
        f"📁 `{file_name}`\n\n"
        "⏳ Main Store වෙත යවමින්..."

    )

    # STEP 1 - MAIN STORE

    try:

        main_message = await upload_to_main(
            app,
            message.chat.id,
            message.id
        )

    except RPCError as error:

        logger.exception(
            "Main Store upload failed: %s",
            error
        )

        await status.edit_text(
            "❌ Main Store වෙත වීඩියෝව යැවීමට නොහැකි වුණා."
        )

        return

    # STEP 2 - BACKUP STORE

    await status.edit_text(

        "✅ Main Store සාර්ථකයි.\n\n"
        "⏳ Backup Store වෙත යවමින්..."

    )

    backup_message = None

    try:

        backup_message = await upload_to_backup(
            app,
            message.chat.id,
            message.id
        )

    except RPCError as error:

        logger.error(
            "Backup Store upload failed: %s",
            error
        )

    # STEP 3 - MONGODB

    try:

        file_id = await save_file(

            file_name,

            main_message.id,

            backup_message.id if backup_message else None,

            video_info["file_size"]

        )

    except Exception as error:

        logger.exception(
            "MongoDB write failed: %s",
            error
        )

        await status.edit_text(

            "⚠️ වීඩියෝව Telegram Store තුළ ගබඩා කළා.\n"
            "නමුත් MongoDB එකට තොරතුරු ඇතුළත් කිරීමට නොහැකි වුණා.\n\n"
            "පරිපාලක පරීක්ෂාවක් අවශ්‍යයි."

        )

        return

    # STEP 4 - GENERATE LINK

    link = await generate_link(file_id)

    if backup_message:

        backup_status = "🟢 Backup Store: සාර්ථකයි"

    else:

        backup_status = "⚠️ Backup Store: අසාර්ථකයි"

    await status.edit_text(

        "🎉 වීඩියෝව ගබඩා කිරීම අවසන්!\n\n"

        f"📁 ගොනුව: `{file_name}`\n\n"

        "🟢 Main Store: සාර්ථකයි\n"

        f"{backup_status}\n"

        "🟢 MongoDB: සාර්ථකයි\n\n"

        "🔗 ඔබගේ වීඩියෝ සබැඳිය:\n"

        f"{link}",

        disable_web_page_preview=True

    )


# -------------------------
# STATISTICS
# -------------------------

@app.on_message(
    filters.private & filters.command("stats")
)
async def stats_handler(client, message):

    if not message.from_user or not is_admin(
        message.from_user.id
    ):
        return

    try:

        total = await get_total_files()

        await message.reply_text(

            "📊 File Store Statistics\n\n"

            f"📁 Total Videos: {total}"

        )

    except Exception as error:

        logger.exception(
            "Statistics error: %s",
            error
        )

        await message.reply_text(
            "MongoDB වෙතින් සංඛ්‍යාලේඛන ලබාගැනීමට නොහැකි වුණා."
        )


# -------------------------
# REPAIR BACKUP
# -------------------------

@app.on_message(
    filters.private & filters.command("repair")
)
async def repair_handler(client, message):

    if not message.from_user or not is_admin(
        message.from_user.id
    ):
        return

    if len(message.command) != 2:

        await message.reply_text(
            "භාවිතය: /repair FILE_ID"
        )

        return

    file_id = message.command[1]

    if not valid_file_id(file_id):

        await message.reply_text(
            "වලංගු File ID එකක් ලබාදෙන්න."
        )

        return

    data = await get_file(file_id)

    if not data:

        await message.reply_text(
            "ගොනුව සොයාගැනීමට නොහැකියි."
        )

        return

    if data.get("backup_message_id"):

        await message.reply_text(
            "මෙම ගොනුවට Backup පිටපතක් දැනටමත් තිබෙනවා."
        )

        return

    try:

        copied = await app.copy_message(

            chat_id=BACKUP_CHANNEL_ID,

            from_chat_id=MAIN_CHANNEL_ID,

            message_id=int(data["main_message_id"])

        )

        await update_file(file_id, {

            "file_name": data["file_name"],

            "main_message_id": data["main_message_id"],

            "backup_message_id": copied.id,

            "file_size": data.get("file_size")

        })

        await message.reply_text(
            "✅ Backup පිටපත සාර්ථකව සකස් කළා."
        )

    except Exception as error:

        logger.exception(
            "Backup repair failed: %s",
            error
        )

        await message.reply_text(
            "❌ Backup පිටපත සකස් කිරීමට නොහැකි වුණා."
        )


# -------------------------
# DELETE VIDEO
# -------------------------

@app.on_message(
    filters.private & filters.command("delete")
)
async def delete_handler(client, message):

    if not message.from_user or not is_admin(
        message.from_user.id
    ):
        return

    if len(message.command) != 2:

        await message.reply_text(
            "භාවිතය: /delete FILE_ID"
        )

        return

    file_id = message.command[1]

    if not valid_file_id(file_id):

        await message.reply_text(
            "වලංගු File ID එකක් ලබාදෙන්න."
        )

        return

    data = await get_file(file_id)

    if not data:

        await message.reply_text(
            "ගොනුව සොයාගැනීමට නොහැකියි."
        )

        return

    await delete_video(
        app,
        data
    )

    try:

        deleted = await delete_file(file_id)

        if deleted:

            await message.reply_text(
                "✅ ගොනුව සහ එහි MongoDB තොරතුරු ඉවත් කළා."
            )

        else:

            await message.reply_text(
                "⚠️ MongoDB තොරතුරු ඉවත් කිරීම තහවුරු කළ නොහැකියි."
            )

    except Exception as error:

        logger.exception(
            "MongoDB delete failed: %s",
            error
        )

        await message.reply_text(
            "ගොනු පිටපත් ඉවත් කළා. "
            "නමුත් MongoDB තොරතුරු ඉවත් කිරීමට නොහැකි වුණා."
        )


# -------------------------
# MAIN APPLICATION
# -------------------------

async def main():

    logger.info(
        "Video Store Bot is starting..."
    )

    await connect_database()

    started = False

    try:

        await app.start()

        started = True

        logger.info(
            "Video Store Bot started successfully!"
        )

        await idle()

    finally:

        if started:

            await app.stop()

        await close_database()

        logger.info(
            "Video Store Bot stopped."
        )


if __name__ == "__main__":

    asyncio.run(main())

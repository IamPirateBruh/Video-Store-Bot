import logging

from pyrogram.errors import RPCError

from config import (
    MAIN_CHANNEL_ID,
    BACKUP_CHANNEL_ID
)

logger = logging.getLogger(__name__)


def get_video_info(message):

    media = message.video or message.document

    if not media:
        return None

    file_name = getattr(media, "file_name", None)

    mime_type = getattr(media, "mime_type", None)

    if not file_name:
        if mime_type == "video/mp4":
            file_name = "video.mp4"
        else:
            return None

    extension = file_name.lower().rsplit(".", 1)[-1]

    if extension not in ("mp4", "mkv"):
        return None

    if mime_type and not (
        mime_type.startswith("video/")
        or mime_type == "application/octet-stream"
    ):
        return None

    return {
        "file_name": file_name,
        "file_size": getattr(media, "file_size", None)
    }


async def upload_to_main(app, source_chat, message_id):

    return await app.copy_message(
        chat_id=MAIN_CHANNEL_ID,
        from_chat_id=source_chat,
        message_id=message_id
    )


async def upload_to_backup(app, source_chat, message_id):

    return await app.copy_message(
        chat_id=BACKUP_CHANNEL_ID,
        from_chat_id=source_chat,
        message_id=message_id
    )


async def send_video_to_user(app, user_id, file_data):

    main_id = file_data.get("main_message_id")
    backup_id = file_data.get("backup_message_id")

    # Try Main Store first.

    if main_id:

        try:
            await app.copy_message(
                chat_id=user_id,
                from_chat_id=MAIN_CHANNEL_ID,
                message_id=int(main_id)
            )

            return True

        except RPCError as error:
            logger.warning(
                "Main Store failed: %s", error
            )

    # Use Backup Store if Main Store is unavailable.

    if backup_id:

        try:
            await app.copy_message(
                chat_id=user_id,
                from_chat_id=BACKUP_CHANNEL_ID,
                message_id=int(backup_id)
            )

            return True

        except RPCError as error:
            logger.error(
                "Backup Store failed: %s", error
            )

    return False


async def delete_stored_video(file_data):

    from pyrogram import Client

    # This function is intentionally not used directly.
    # Use delete_video() below with the running bot client.
    raise NotImplementedError


async def delete_video(app, file_data):

    for channel_id, message_id in (
        (
            MAIN_CHANNEL_ID,
            file_data.get("main_message_id")
        ),
        (
            BACKUP_CHANNEL_ID,
            file_data.get("backup_message_id")
        )
    ):

        if not message_id:
            continue

        try:
            await app.delete_messages(
                channel_id,
                int(message_id)
            )

        except RPCError as error:
            logger.warning(
                "Could not delete message %s: %s",
                message_id,
                error
            )

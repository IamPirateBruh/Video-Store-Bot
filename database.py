import json

from config import DATABASE_CHANNEL_ID


async def save_file(
    app,
    file_name,
    main_message_id,
    backup_message_id,
    file_size=None
):
    data = {
        "file_name": file_name,
        "main_message_id": main_message_id,
        "backup_message_id": backup_message_id,
        "file_size": file_size
    }

    message = await app.send_message(
        DATABASE_CHANNEL_ID,
        json.dumps(data, ensure_ascii=False)
    )

    # Database Channel message ID is the unique File ID.
    return message.id


async def get_file(app, file_id):
    try:
        message = await app.get_messages(
            DATABASE_CHANNEL_ID,
            int(file_id)
        )

        if not message or not message.text:
            return None

        data = json.loads(message.text)

        if not data.get("main_message_id"):
            return None

        data["file_id"] = int(file_id)

        return data

    except (ValueError, TypeError):
        return None


async def update_file(app, file_id, data):
    await app.edit_message_text(
        DATABASE_CHANNEL_ID,
        int(file_id),
        json.dumps(data, ensure_ascii=False)
    )


async def delete_file(app, file_id):
    await app.delete_messages(
        DATABASE_CHANNEL_ID,
        int(file_id)
    )


async def get_total_files(app):
    total = 0

    async for message in app.get_chat_history(
        DATABASE_CHANNEL_ID
    ):
        if not message.text:
            continue

        try:
            data = json.loads(message.text)

            if data.get("main_message_id"):
                total += 1

        except (ValueError, TypeError):
            continue

    return total

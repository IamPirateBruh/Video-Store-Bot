import secrets
from datetime import datetime, timezone

from pymongo import AsyncMongoClient

from config import (
    MONGODB_URI,
    MONGODB_DATABASE,
    MONGODB_COLLECTION
)


client = None
collection = None


async def connect_database():
    global client, collection

    client = AsyncMongoClient(
        MONGODB_URI,
        serverSelectionTimeoutMS=10000,
        appname="VideoStoreBot"
    )

    await client.admin.command("ping")

    database = client[MONGODB_DATABASE]

    collection = database[MONGODB_COLLECTION]

    await collection.create_index("file_name")

    print("MongoDB connected successfully!")


async def close_database():
    global client

    if client:
        await client.close()
        client = None


async def save_file(
    file_name,
    main_message_id,
    backup_message_id,
    file_size=None
):
    file_id = secrets.token_urlsafe(12)

    data = {
        "_id": file_id,
        "file_name": file_name,
        "main_message_id": main_message_id,
        "backup_message_id": backup_message_id,
        "file_size": file_size,
        "created_at": datetime.now(timezone.utc)
    }

    await collection.insert_one(data)

    return file_id


async def get_file(file_id):

    data = await collection.find_one({
        "_id": file_id
    })

    if not data:
        return None

    data["file_id"] = data.pop("_id")

    return data


async def update_file(file_id, data):

    allowed_fields = {
        "file_name",
        "main_message_id",
        "backup_message_id",
        "file_size"
    }

    update_data = {
        key: value
        for key, value in data.items()
        if key in allowed_fields
    }

    result = await collection.update_one(
        {"_id": file_id},
        {"$set": update_data}
    )

    return result.modified_count > 0 or result.matched_count > 0


async def delete_file(file_id):

    result = await collection.delete_one({
        "_id": file_id
    })

    return result.deleted_count > 0


async def get_total_files():

    return await collection.count_documents({})

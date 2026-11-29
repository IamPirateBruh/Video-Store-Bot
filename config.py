import os


def get_env(name):
    value = os.getenv(name)

    if not value:
        raise ValueError(
            f"Missing environment variable: {name}"
        )

    return value


API_ID = int(get_env("API_ID"))
API_HASH = get_env("API_HASH")
BOT_TOKEN = get_env("BOT_TOKEN")

MAIN_CHANNEL_ID = int(get_env("MAIN_CHANNEL_ID"))
BACKUP_CHANNEL_ID = int(get_env("BACKUP_CHANNEL_ID"))

FORCE_SUB_CHANNEL = get_env("FORCE_SUB_CHANNEL")
FORCE_SUB_URL = get_env("FORCE_SUB_URL")

MONGODB_URI = get_env("MONGODB_URI")

MONGODB_DATABASE = os.getenv(
    "MONGODB_DATABASE",
    "video_store"
)

MONGODB_COLLECTION = os.getenv(
    "MONGODB_COLLECTION",
    "files"
)

ADMIN_IDS = {
    int(user_id.strip())
    for user_id in get_env("ADMIN_IDS").split(",")
    if user_id.strip()
}

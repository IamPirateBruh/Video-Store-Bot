import os


def get_env(name):
    value = os.getenv(name)
    if not value:
        raise ValueError(f"Missing environment variable: {name}")
    return value


API_ID = int(get_env("API_ID"))
API_HASH = get_env("API_HASH")
BOT_TOKEN = get_env("BOT_TOKEN")

MAIN_CHANNEL_ID = int(get_env("MAIN_CHANNEL_ID"))
BACKUP_CHANNEL_ID = int(get_env("BACKUP_CHANNEL_ID"))
DATABASE_CHANNEL_ID = int(get_env("DATABASE_CHANNEL_ID"))

FORCE_SUB_CHANNEL = get_env("FORCE_SUB_CHANNEL")
FORCE_SUB_URL = get_env("FORCE_SUB_URL")

ADMIN_IDS = {
    int(user_id.strip())
    for user_id in get_env("ADMIN_IDS").split(",")
    if user_id.strip()
}

import os
import threading
import logging
from typing import Optional
from pymongo import MongoClient
from pymongo.database import Database
from pymongo.collection import Collection
from shortener_bot.config.settings import settings

logger = logging.getLogger(__name__)


class DatabaseManager:
    _instance: Optional["DatabaseManager"] = None
    _lock = threading.Lock()
    _client: Optional[MongoClient] = None
    _db: Optional[Database] = None

    def __new__(cls):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self):
        pass

    def _connect(self):
        client = None
        try:
            mongo_url = settings.database.mongo_url or os.environ.get("MONGO_URL", "")
            client = MongoClient(mongo_url)
            db_obj = client[settings.database.db_name]
            self._create_indexes(db_obj)
            self._client = client
            self._db = db_obj
            logger.info("MongoDB connected successfully")
        except Exception as e:
            self._client = None
            self._db = None
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass
            logger.error(f"MongoDB connection failed: {e}")
            raise

    def _create_indexes(self, db_obj: Optional[Database] = None):
        target_db = db_obj if db_obj is not None else self._db
        users = target_db["users"]
        files = target_db["files"]
        queue = target_db["queue"]
        scheduled = target_db["scheduled_posts"]

        users.create_index("chat_id", unique=True, background=True)
        files.create_index("file_key", background=True)
        files.create_index("batch_id", background=True)
        queue.create_index("delete_at", background=True)
        scheduled.create_index("scheduled_at", background=True)

    @property
    def db(self) -> Database:
        if self._db is None:
            with self._lock:
                if self._db is None:
                    self._connect()
        return self._db

    @property
    def users(self) -> Collection:
        return self.db["users"]

    @property
    def files(self) -> Collection:
        return self.db["files"]

    @property
    def queue(self) -> Collection:
        return self.db["queue"]

    @property
    def admins(self) -> Collection:
        return self.db["admins"]

    @property
    def channels(self) -> Collection:
        return self.db["update_channels"]

    @property
    def tutorials(self) -> Collection:
        return self.db["tutorials"]

    @property
    def auto_channels(self) -> Collection:
        return self.db["auto_channels"]

    @property
    def stats(self) -> Collection:
        return self.db["bot_stats"]

    @property
    def banned(self) -> Collection:
        return self.db["banned_users"]

    @property
    def force_sub(self) -> Collection:
        return self.db["force_subscribe"]

    @property
    def bot_settings(self) -> Collection:
        return self.db["bot_settings"]

    @property
    def categories(self) -> Collection:
        return self.db["categories"]

    @property
    def scheduled_posts(self) -> Collection:
        return self.db["scheduled_posts"]


db = DatabaseManager()
import os
from pathlib import Path

from dotenv import load_dotenv

version_num = "1.1.0"


class Settings:
    def __init__(self):
        # 显式指定 .env 路径，避免依赖启动时的当前工作目录
        load_dotenv(Path(__file__).resolve().parent.parent.parent / ".env")
        self.webui_username = os.getenv("WEBUI_USERNAME")
        self.webui_password = os.getenv("WEBUI_PASSWORD")
        self.host = os.getenv("HOST", "127.0.0.1")
        # 仅监听本机时才允许空用户名/密码登录
        self.local_only = self.host in ("127.0.0.1", "localhost", "::1")
        self.port = int(os.getenv("PORT", "7860"))
        # LLM
        self.llm_api_base = self._required("LLM_API_BASE")
        self.llm_api_key = self._required("LLM_API_KEY")
        self.llm_model = self._required("LLM_MODEL")
        self.storage_secret = self._required(
            "STORAGE_SECRET"
        )  # you need this to use the storage
        self.language = os.getenv("LANGUAGE", "简体中文")

    def _required(self, key: str):
        value = os.getenv(key)
        if not value:
            raise ValueError(f"Missing required environment variable: {key}")

        return value


settings = Settings()

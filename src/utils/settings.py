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
        # 上下文窗口：启动时优先探测服务端，以下是探测失败时的回落值
        self.llm_context_window = self._optional_int("LLM_CONTEXT_WINDOW", 65536)
        # 其它预算量（输出预留、输入上限等）都从窗口推导，不再单独配置
        self.llm_context_probe = os.getenv("LLM_CONTEXT_PROBE", "auto").strip().lower() not in (
            "off",
            "0",
            "false",
            "no",
        )

    def _required(self, key: str):
        value = os.getenv(key)
        if not value:
            raise ValueError(f"Missing required environment variable: {key}")

        return value

    def _optional_int(self, key: str, default: int) -> int:
        raw = (os.getenv(key) or "").strip()
        if not raw:
            return default
        try:
            value = int(raw)
        except ValueError:
            return default
        return value if value > 0 else default


settings = Settings()

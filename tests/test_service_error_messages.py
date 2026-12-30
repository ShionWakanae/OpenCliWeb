import asyncio
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AuthenticationError,
    RateLimitError,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

os.environ.setdefault("STORAGE_SECRET", "test-secret")
os.environ.setdefault("LLM_API_BASE", "http://127.0.0.1:8080/v1")
os.environ.setdefault("LLM_API_KEY", "test-key")
os.environ.setdefault("LLM_MODEL", "test-model")

from opencli.OpenCLITool import CommandResult
from services import opencli_service as svc_mod
from services.opencli_service import friendly_llm_error
from utils.model_capabilities import ModelCapabilities


class _FakeRequest:
    method = "POST"
    url = "http://127.0.0.1:8080/v1/chat/completions"
    headers = {}


class _FakeResponse:
    """最小 response 替身：OpenAI 异常只需要 status_code / request / headers。"""

    def __init__(self, status_code):
        self.status_code = status_code
        self.request = _FakeRequest()
        self.headers = {}
        self.text = "{}"
        # 新版 OpenAI SDK（如 CI 上的 3.x）会对 response 做脱敏检查，需要这两个属性
        self.history = []
        self.next_request = None


def _request():
    return _FakeRequest()


def _status_error(cls, status_code):
    response = _FakeResponse(status_code)
    return cls(
        "raw provider detail",
        response=response,
        body={"error": {"message": "raw provider detail"}},
    )


class FriendlyLlmErrorTests(unittest.TestCase):
    def test_timeout(self):
        message = friendly_llm_error(APITimeoutError(request=_request()))
        self.assertIn("超时", message)

    def test_connection_error(self):
        message = friendly_llm_error(APIConnectionError(request=_request()))
        self.assertIn("无法连接 LLM 服务", message)
        self.assertIn("LLM_API_BASE", message)

    def test_authentication_error(self):
        message = friendly_llm_error(_status_error(AuthenticationError, 401))
        self.assertIn("鉴权失败", message)
        self.assertNotIn("raw provider detail", message)

    def test_rate_limit(self):
        message = friendly_llm_error(_status_error(RateLimitError, 429))
        self.assertIn("限流", message)

    def test_other_status_error_mentions_http_code(self):
        message = friendly_llm_error(_status_error(APIStatusError, 500))
        self.assertIn("HTTP 500", message)

    def test_unknown_error_gets_generic_retry_hint(self):
        message = friendly_llm_error(RuntimeError("raw detail"))
        self.assertIn("请稍后重试", message)
        self.assertIn("日志", message)
        self.assertNotIn("raw detail", message)


class ServiceInitHintTests(unittest.TestCase):
    def test_missing_node_points_to_node_not_site_list(self):
        node_failed = CommandResult(success=False, error="'node' 不是内部或外部命令")
        with patch.object(
            svc_mod, "execute_any_command", return_value=node_failed
        ), patch.object(svc_mod, "OpenCLITool") as tool_cls, patch.object(
            svc_mod, "log"
        ):
            svc = svc_mod.OpenCLIService()

        self.assertIn("Node.js", svc.fatal_error)
        self.assertNotIn("站点列表", svc.fatal_error)
        tool_cls.assert_not_called()

    def test_missing_opencli_points_to_install_command(self):
        node_ok = CommandResult(success=True, stdout="v22.1.0\n")
        cli_failed = CommandResult(
            success=False, error="'opencli' 不是内部或外部命令"
        )
        with patch.object(
            svc_mod, "execute_any_command", side_effect=[node_ok, cli_failed]
        ), patch.object(svc_mod, "OpenCLITool") as tool_cls, patch.object(
            svc_mod, "log"
        ):
            svc = svc_mod.OpenCLIService()

        self.assertIn("npm install -g @jackwener/opencli", svc.fatal_error)
        self.assertNotIn("站点列表", svc.fatal_error)
        tool_cls.assert_not_called()

    def test_site_list_failure_logs_real_error_and_gives_actionable_hint(self):
        node_ok = CommandResult(success=True, stdout="v22.1.0\n")
        cli_ok = CommandResult(success=True, stdout="2.2.0\n")
        with patch.object(
            svc_mod, "execute_any_command", side_effect=[node_ok, cli_ok]
        ), patch.object(
            svc_mod,
            "OpenCLITool",
            side_effect=ValueError("获取网站列表失败!"),
        ), patch.object(svc_mod, "log") as mock_log, patch("builtins.print"):
            svc = svc_mod.OpenCLIService()

        self.assertIn("站点列表", svc.fatal_error)
        self.assertIn("opencli --help", svc.fatal_error)
        logs = " ".join(str(c.args[0]) for c in mock_log.call_args_list)
        self.assertIn("获取网站列表失败!", logs)


class StreamAnswerFriendlyErrorTests(unittest.TestCase):
    @staticmethod
    def _collect(create_agent_side_effect):
        caps = ModelCapabilities(window=4096, source="配置（探测已禁用）")
        bare_service = svc_mod.OpenCLIService.__new__(svc_mod.OpenCLIService)
        bare_service.fatal_error = None
        with patch.object(
            svc_mod.model_capabilities, "current", return_value=caps
        ), patch.object(
            svc_mod, "create_agent", side_effect=create_agent_side_effect
        ), patch.object(svc_mod, "log") as mock_log, patch("builtins.print"):
            async def consume():
                return [event async for event in bare_service.stream_answer("q")]

            events = asyncio.run(consume())
        return events, mock_log

    def test_agent_setup_failure_becomes_friendly_event_stream(self):
        events, mock_log = self._collect(RuntimeError("secret stack detail 123"))

        self.assertEqual(events[-1]["type"], "status")
        self.assertFalse(events[-1]["got_answer"])
        token = next(e for e in events if e["type"] == "token")
        self.assertTrue(token["text"].startswith("📛"))
        self.assertIn("请稍后重试", token["text"])
        self.assertNotIn("secret stack detail 123", token["text"])
        trace_text = " ".join(
            str(e.get("message")) for e in events if e["type"] == "trace"
        )
        self.assertNotIn("secret stack detail 123", trace_text)
        # 真正的错误进了日志
        logs = " ".join(str(c.args[0]) for c in mock_log.call_args_list)
        self.assertIn("secret stack detail 123", logs)

    def test_openai_auth_error_shows_specific_hint(self):
        error = _status_error(AuthenticationError, 401)
        events, _ = self._collect(error)

        token = next(e for e in events if e["type"] == "token")
        self.assertIn("鉴权失败", token["text"])
        self.assertNotIn("raw provider detail", token["text"])


if __name__ == "__main__":
    unittest.main()

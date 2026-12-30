import asyncio
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

os.environ.setdefault("STORAGE_SECRET", "test-secret")
os.environ.setdefault("LLM_API_BASE", "http://127.0.0.1:8080/v1")
os.environ.setdefault("LLM_API_KEY", "test-key")
os.environ.setdefault("LLM_MODEL", "test-model")

from utils import model_capabilities as mc
from utils.model_capabilities import ModelCapabilities, probe


class ModelCapabilitiesTests(unittest.TestCase):
    def setUp(self):
        mc._capabilities = None
        self.base = "http://127.0.0.1:8080/v1"
        self.models_url = "http://127.0.0.1:8080/v1/models"
        self.props_url = "http://127.0.0.1:8080/props"
        self.slots_url = "http://127.0.0.1:8080/slots"
        self.show_url = "http://127.0.0.1:8080/api/show"

    def _fetcher(self, responses):
        def fetch(url, headers, timeout, payload=None):
            if url not in responses:
                raise HTTPError(url, 404, "not found", None, None)
            value = responses[url]
            if isinstance(value, Exception):
                raise value
            return value
        return fetch

    def test_strata_models_card(self):
        responses = {
            self.models_url: {
                "data": [
                    {
                        "id": "test-model",
                        "max_model_len": 262144,
                        "context_length": 262144,
                        "meta": {"n_ctx": 262144},
                        "limit": {"output": 32768},
                    }
                ]
            }
        }
        caps = probe(self.base, "k", "test-model", fetcher=self._fetcher(responses))
        self.assertEqual(caps.window, 262144)
        self.assertEqual(caps.output_cap, 32768)
        self.assertIn("max_model_len", caps.source)

    def test_llama_props_corrected_by_slots(self):
        responses = {
            self.models_url: HTTPError(self.models_url, 404, "not found", None, None),
            self.props_url: {"default_generation_settings": {"n_ctx": 4096}},
            self.slots_url: [{"n_ctx": 8192}],
        }
        caps = probe(self.base, "k", "test-model", fetcher=self._fetcher(responses))
        self.assertEqual(caps.window, 8192)
        self.assertIn("校正", caps.source)
        self.assertEqual(caps.tokenizer_mode, "llama_cpp")

    def test_ignores_training_context(self):
        responses = {
            self.models_url: {
                "data": [{"id": "test-model", "meta": {"n_ctx_train": 131072}}]
            },
            self.props_url: {"default_generation_settings": {"n_ctx": 8192}},
        }
        caps = probe(self.base, "k", "test-model", fetcher=self._fetcher(responses))
        self.assertEqual(caps.window, 8192)
        self.assertIn("/props", caps.source)

    def test_ollama_show(self):
        responses = {
            self.show_url: {
                "model_info": {
                    "general.architecture": "qwen3",
                    "qwen3.context_length": 32768,
                }
            }
        }
        caps = probe(self.base, "k", "test-model", fetcher=self._fetcher(responses))
        self.assertEqual(caps.window, 32768)
        self.assertIn("qwen3.context_length", caps.source)

    def test_fallback_when_all_probes_fail(self):
        def forbidden(url, headers, timeout, payload=None):
            raise URLError("connection refused")

        caps = probe(self.base, "k", "test-model", fetcher=forbidden)
        self.assertEqual(caps.window, mc.settings.llm_context_window)
        self.assertEqual(caps.source, "配置默认值")
        self.assertEqual(len(caps.errors), 4)

    def test_probe_disabled_does_not_fetch(self):
        def forbidden(url, headers, timeout, payload=None):
            raise AssertionError("probe should not fetch when disabled")

        caps = probe(
            self.base,
            "k",
            "test-model",
            probe_enabled=False,
            fetcher=forbidden,
        )
        self.assertEqual(caps.window, mc.settings.llm_context_window)
        self.assertIn("探测已禁用", caps.source)

    def test_base_url_trailing_v1_is_stripped(self):
        seen = []

        def fetch(url, headers, timeout, payload=None):
            seen.append(url)
            if url == self.models_url:
                return {"data": [{"id": "test-model", "max_model_len": 16384}]}
            raise HTTPError(url, 404, "not found", None, None)

        probe("http://127.0.0.1:8080/v1/", "k", "test-model", fetcher=fetch)
        self.assertEqual(seen[0], self.models_url)

    def test_initialize_caches_without_logging(self):
        found = ModelCapabilities(
            window=32768,
            source="/props → default_generation_settings.n_ctx",
            output_cap=4096,
        )
        with patch.object(mc, "probe", return_value=found):
            with patch.object(mc, "log") as mock_log:
                caps = mc.initialize()
        self.assertIs(caps, found)
        mock_log.assert_not_called()

    def test_context_tag(self):
        self.assertEqual(
            ModelCapabilities(1, source="/props → n_ctx").context_tag(),
            "probed:/props",
        )
        self.assertEqual(
            ModelCapabilities(1, source="/v1/models → max_model_len").context_tag(),
            "probed:/v1/models",
        )
        self.assertEqual(
            ModelCapabilities(1, source="配置（探测已禁用）").context_tag(),
            "configured",
        )
        self.assertEqual(
            ModelCapabilities(1, source="配置默认值").context_tag(),
            "fallback",
        )

    def test_provider_log_line_contains_context(self):
        from services import opencli_service as svc

        class StopAgent(Exception):
            pass

        caps = ModelCapabilities(window=9500, source="配置（探测已禁用）")
        # 绕过懒加载单例的环境自检（Linux 无 cmd，会直接 fatal_error 收尾）
        bare_service = svc.OpenCLIService.__new__(svc.OpenCLIService)
        bare_service.fatal_error = None
        with patch.object(svc, "service", bare_service), patch.object(
            svc.model_capabilities, "current", return_value=caps
        ), patch.object(svc, "log") as mock_log, patch.object(
            svc, "create_agent", side_effect=StopAgent
        ), patch("builtins.print"):
            async def consume():
                return [event async for event in svc.service.stream_answer("q")]

            events = asyncio.run(consume())
        logs = [str(call.args[0]) for call in mock_log.call_args_list]
        self.assertTrue(
            any("[Service] LLM:" in m and "ctx 9500 (configured)" in m for m in logs)
        )
        # create_agent 失败也转为友好事件流收尾，不再向上抛异常
        self.assertEqual(
            events[-1], {"type": "status", "got_answer": False, "source": "error"}
        )

    def test_current_probes_once_per_process(self):
        caps = ModelCapabilities(window=16384, source="/props → n_ctx")
        with patch.object(mc, "probe", return_value=caps) as mock_probe:
            self.assertIs(mc.current(), caps)
            self.assertIs(mc.current(), caps)
        self.assertEqual(mock_probe.call_count, 1)


if __name__ == "__main__":
    unittest.main()

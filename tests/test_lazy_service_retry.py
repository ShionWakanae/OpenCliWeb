import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

os.environ.setdefault("STORAGE_SECRET", "test-secret")
os.environ.setdefault("LLM_API_BASE", "http://127.0.0.1:8080/v1")
os.environ.setdefault("LLM_API_KEY", "test-key")
os.environ.setdefault("LLM_MODEL", "test-model")

from services import opencli_service as svc_mod


class _FlakyService:
    """第一次构造抛异常，第二次成功。"""

    calls = 0

    def __init__(self):
        _FlakyService.calls += 1
        if _FlakyService.calls == 1:
            raise RuntimeError("boom")
        self.fatal_error = None

    def stream_answer(self):
        return "healthy"


class _FatalThenHealthyService:
    """第一次构造成功但自检失败（fatal_error 非空），第二次成功。"""

    calls = 0

    def __init__(self):
        _FatalThenHealthyService.calls += 1
        self.fatal_error = "环境自检未通过" if _FatalThenHealthyService.calls == 1 else None

    def stream_answer(self):
        return "healthy"


class LazyServiceRetryTests(unittest.TestCase):
    def setUp(self):
        self._saved_instance = svc_mod._LazyService._instance
        svc_mod._LazyService._instance = None
        _FlakyService.calls = 0
        _FatalThenHealthyService.calls = 0

    def tearDown(self):
        svc_mod._LazyService._instance = self._saved_instance

    def test_constructor_exception_is_retried_not_cached_forever(self):
        lazy = svc_mod._LazyService()
        with mock.patch.object(svc_mod, "OpenCLIService", _FlakyService):
            failed = lazy.ensure()
            self.assertIn("服务初始化失败", failed.fatal_error)
            self.assertEqual(_FlakyService.calls, 1)

            # 普通属性访问不会重复触发初始化（重试只发生在 ensure()）
            self.assertIsNotNone(failed.stream_answer)
            self.assertEqual(_FlakyService.calls, 1)

            # 环境修好后再 ensure 重新初始化并恢复正常
            healthy = lazy.ensure()
            self.assertEqual(_FlakyService.calls, 2)
            self.assertIsNone(healthy.fatal_error)
            self.assertEqual(lazy.stream_answer(), "healthy")

            # 成功的实例被缓存
            self.assertIs(lazy.ensure(), healthy)
            self.assertEqual(_FlakyService.calls, 2)

    def test_fatal_error_from_doctor_is_retried(self):
        lazy = svc_mod._LazyService()
        with mock.patch.object(svc_mod, "OpenCLIService", _FatalThenHealthyService):
            first = lazy.ensure()
            self.assertEqual(first.fatal_error, "环境自检未通过")

            second = lazy.ensure()
            self.assertEqual(_FatalThenHealthyService.calls, 2)
            self.assertIsNone(second.fatal_error)
            self.assertEqual(lazy.stream_answer(), "healthy")


if __name__ == "__main__":
    unittest.main()

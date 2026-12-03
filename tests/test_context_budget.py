import asyncio
import os
from collections import defaultdict
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

os.environ.setdefault("STORAGE_SECRET", "test-secret")
os.environ.setdefault("LLM_API_BASE", "http://127.0.0.1:8080/v1")
os.environ.setdefault("LLM_API_KEY", "test-key")
os.environ.setdefault("LLM_MODEL", "test-model")

from utils import context_budget as cb
from utils.context_budget import (
    HARD_HINT,
    OVERSIZE_CHARS,
    OVERSIZE_HINT,
    Budget,
    TokenEstimator,
    build_budget,
    derive_reserve,
    is_over_budget,
)


class FakeCaps:
    def __init__(self, window=65536, output_cap=None, source="/props → n_ctx"):
        self.window = window
        self.output_cap = output_cap
        self.source = source


class BudgetTests(unittest.TestCase):
    def test_reserve_is_tenth_of_window_clamped(self):
        self.assertEqual(derive_reserve(65536), 5000)   # 6553 → 上限 5000
        self.assertEqual(derive_reserve(32768), 3276)   # 窗口的 1/10
        self.assertEqual(derive_reserve(8192), 2000)    # 819 → 下限 2000

    def test_auto_budget_from_window(self):
        budget = build_budget(FakeCaps(65536))
        self.assertEqual(budget.input_limit, 65536 - 5000 - 2048)
        self.assertEqual(budget.max_output_tokens, 5000)
        self.assertEqual(budget.hard_threshold, int(58488 * 0.95))

    def test_output_cap_from_server(self):
        budget = build_budget(FakeCaps(65536, output_cap=32768))
        self.assertEqual(budget.input_limit, 65536 - 32768 - 2048)
        self.assertEqual(budget.max_output_tokens, 32768)

    def test_budget_scales_with_window(self):
        small = build_budget(FakeCaps(8192))
        large = build_budget(FakeCaps(131072))
        self.assertGreater(large.input_limit, small.input_limit)
        self.assertGreater(large.max_output_tokens, small.max_output_tokens)

    def test_small_window_keeps_minimum(self):
        budget = build_budget(FakeCaps(2048))
        self.assertGreaterEqual(budget.input_limit, 1024)
        self.assertGreaterEqual(budget.max_output_tokens, 1024)

    def test_invalid_window_falls_back(self):
        budget = build_budget(FakeCaps(0))
        self.assertEqual(budget.window, 65536)
        self.assertEqual(budget.input_limit, 65536 - 5000 - 2048)

    def test_is_over_budget_boundary(self):
        budget = Budget(
            window=65536,
            output_cap=4096,
            input_limit=10000,
            hard_threshold=9500,
            max_output_tokens=4096,
        )
        self.assertFalse(is_over_budget(budget, 9499))
        self.assertTrue(is_over_budget(budget, 9500))
        self.assertTrue(is_over_budget(budget, 99999))


class EstimatorTests(unittest.TestCase):
    def test_cjk_counts_more_than_ascii(self):
        self.assertEqual(TokenEstimator.count_units("中文"), 2)
        self.assertEqual(TokenEstimator.count_units("abcd"), 1)

    def test_estimate_includes_tools_and_messages(self):
        tools = [{"function": {"name": "cmd_exec", "description": "x" * 40}}]
        est = TokenEstimator(tools)
        messages = [
            {"role": "system", "content": "你好"},
            {"role": "user", "content": "hello world"},
        ]
        self.assertGreater(est.estimate(messages), est.count_units("你好hello world"))

    def test_observe_calibrates_ratio(self):
        est = TokenEstimator([])
        messages = [{"role": "user", "content": "中文内容" * 20}]
        before = est.estimate(messages)
        est.observe(before * 2, before)
        self.assertAlmostEqual(est.ratio, 2.0)
        # 内部用浮点累加后取整，允许 1 个 token 的舍入差
        self.assertAlmostEqual(est.estimate(messages), before * 2, delta=1)

    def test_observe_ignores_bad_values(self):
        est = TokenEstimator([])
        est.observe(None, 100)
        est.observe(-1, 100)
        est.observe(100, 0)
        self.assertIsNone(est.ratio)

    def test_observe_clamps_ratio(self):
        est = TokenEstimator([])
        est.observe(10000, 100)
        self.assertLessEqual(est.ratio, 3.0)
        est2 = TokenEstimator([])
        est2.observe(1, 100)
        self.assertGreaterEqual(est2.ratio, 0.5)

    def test_hints_are_distinct(self):
        self.assertEqual(OVERSIZE_CHARS, 2500)
        self.assertIn("不是", OVERSIZE_HINT)
        self.assertIn("--limit", OVERSIZE_HINT)
        self.assertIn("不要再调用", HARD_HINT)
        self.assertNotEqual(OVERSIZE_HINT, HARD_HINT)


class AgentBudgetTests(unittest.TestCase):
    def _make_agent(self):
        from opencli.IntelligentAgent import IntelligentCLIAgent

        tools = [{"type": "function", "function": {"name": "cmd_exec"}}]
        opencli_tool = MagicMock()
        opencli_tool.get_tools.return_value = tools
        opencli_tool.tools_called = defaultdict(int)
        opencli_tool.prompt = "site list"
        caps = FakeCaps(65536, output_cap=4096)
        with patch(
            "opencli.IntelligentAgent.model_capabilities.current", return_value=caps
        ):
            agent = IntelligentCLIAgent(
                client=MagicMock(), model="m", opencli_tool=opencli_tool, verbose=False
            )
        return agent

    def test_agent_uses_budget_for_max_tokens(self):
        agent = self._make_agent()  # mock 里服务端上报 output_cap=4096，优先采用
        self.assertEqual(agent.max_output_tokens, 4096)
        self.assertEqual(agent.budget.input_limit, 65536 - 4096 - 2048)

    def _run_with_toolcall(self, agent, tool_result):
        """让 LLM 每轮都发起同一个 toolcall，返回 agent._run 的全部事件。"""
        agent.estimator = MagicMock()
        agent.estimator.estimate.return_value = 99999
        agent.estimator.observe.return_value = None

        class Func:
            name = "cmd_exec"
            arguments = "{}"

        class ToolCall:
            index = 0
            id = "call_1"
            function = Func()

        class Delta:
            content = None
            reasoning = None
            reasoning_content = None
            tool_calls = [ToolCall()]

        class Chunk:
            usage = None
            choices = [MagicMock(delta=Delta())]

        async def fake_stream(**kwargs):
            yield Chunk()

        agent.client.chat.completions.create = AsyncMock(side_effect=lambda **kw: fake_stream())
        agent.opencli_tool.execute.return_value = tool_result

        async def collect():
            return [event async for event in agent._run("test")]

        return asyncio.run(collect())

    def test_small_result_gets_hard_hint(self):
        agent = self._make_agent()
        events = self._run_with_toolcall(agent, {"data": "x" * 100})

        contents = [
            e["text_content"]
            for e in events
            if e["type"] == "tool" and e["stage"] == "←"
        ]
        self.assertTrue(contents)
        self.assertEqual(contents[0], HARD_HINT)

    def test_oversize_result_gets_oversize_hint(self):
        agent = self._make_agent()
        events = self._run_with_toolcall(agent, {"data": "x" * 3000})

        contents = [
            e["text_content"]
            for e in events
            if e["type"] == "tool" and e["stage"] == "←"
        ]
        self.assertTrue(contents)
        self.assertEqual(contents[0], OVERSIZE_HINT)

    def test_oversize_and_hard_share_notice_counter(self):
        """两种提示共用 final_notice：两次后强制收尾，不再有 tool ← 事件。"""
        agent = self._make_agent()
        events = self._run_with_toolcall(agent, {"data": "x" * 3000})

        tool_results = [e for e in events if e["type"] == "tool" and e["stage"] == "←"]
        done_events = [e for e in events if e["type"] == "done"]

        self.assertEqual(len(tool_results), 2)  # 第 3 轮已强制收尾，不再到 tool 阶段
        self.assertTrue(all(e["text_content"] == OVERSIZE_HINT for e in tool_results))
        self.assertTrue(done_events)
        self.assertIn("已获取的全部数据", done_events[-1]["text"])


if __name__ == "__main__":
    unittest.main()

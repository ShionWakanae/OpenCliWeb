"""上下文预算管理：估算输入 token、分档判定、生成省略/收尾提示语。

只做「事前拦截」：tool 结果进入 messages 之前先估算总量，超限则不纳入真实数据，
改为一条提示语。这样 messages 里的每条消息天然都在预算内，不需要事后压缩。

注意：tool 消息必须保留 tool_call_id 与 assistant 的 tool_calls 配对，
所以「忽略本次结果」= 替换 content，而不是不追加消息。
"""

import json
from dataclasses import dataclass
from typing import Any, Optional, Sequence


# tool 结果因上下文容量未纳入，但查询本身有结果。
SOFT_HINT = (
    "【上下文限制·结果未纳入】本次查询确实返回了数据，但因上下文容量限制未纳入对话"
    "（不是“无数据”）。为避免超限，请缩小查询范围、减少查询次数，"
    "或在命令中使用 --limit / result_trim 参数。重复相同查询不会获得数据。"
)

# 整体已接近上限：要求 LLM 立刻收尾，不要再调用工具。
HARD_HINT = (
    "【上下文即将耗尽】本次查询结果未纳入。上下文容量即将达到上限，"
    "请立即基于以上已获取的信息给出最终答案，不要再调用任何工具；"
    "如信息不足，请如实说明不足并给出当前能得出的最好结论。"
)

# 两次硬收尾后 LLM 仍坚持 toolcall：丢弃该轮 assistant(tool_calls)，改发这条 user 消息。
FORCED_FINAL_HINT = (
    "上下文容量已达上限，禁止再调用任何工具。"
    "请立即基于以上已获取的信息给出最终答案。"
)

# 强制收尾轮仍返回 toolcall，或循环耗尽时的兜底回答。
REPEAT_DONE = (
    "检测到相同的工具和参数被反复调用，已停止工具调用。"
    "以上是已获取的全部数据，请据此作答；如信息不足，请缩小查询范围后重新提问。"
)

OVERFLOW_DONE = (
    "工具调用轮次已达上限，已停止查询。"
    "以上是已获取的全部数据，请据此作答；如信息不足，请缩小查询范围后重新提问。"
)

FALLBACK_DONE = (
    "因上下文容量限制已停止工具调用。"
    "以上是已获取的全部数据，请据此作答；如信息不足，请缩小查询范围后重新提问。"
)


@dataclass
class Budget:
    """一次问答的输入预算。所有值都是 token 数。"""

    window: int
    output_cap: int
    input_limit: int
    soft_threshold: int
    hard_threshold: int
    max_output_tokens: int
    source: str = ""

    @property
    def reserve(self) -> int:
        return max(0, self.window - self.input_limit - self.max_output_tokens)


def derive_reserve(window: int) -> int:
    """输出预留 = 窗口的 1/10，钳制在 2000–5000 tokens。"""
    return max(2000, min(5000, window // 10))


def build_budget(caps: Any) -> Budget:
    """只由窗口值构造预算——所有其它量都从这里推导，不再让用户逐项配置。

    - 窗口：启动时探测到的值，或配置/默认的 LLM_CONTEXT_WINDOW；
    - 输出预留：derive_reserve(window)，服务端上报了 output_cap 则优先用它；
    - 输入预算：窗口 − 输出预留 − 安全余量（窗口的 1/32，至少 1024）；
    - 85% 触发软省略，95% 触发硬收尾，中间留出滞回空间避免每轮都省略。
    """
    window = _positive(getattr(caps, "window", None), 65536)
    reserve = derive_reserve(window)
    margin = max(1024, window // 32)
    output_cap = _positive(getattr(caps, "output_cap", None), reserve)

    input_limit = window - output_cap - margin
    if input_limit < 1024:
        input_limit = max(1024, window // 2)

    # 输入限得越紧，输出留得越少，但不能小到没法生成答案。
    headroom = max(1024, window - input_limit)
    max_output = min(output_cap, headroom)

    return Budget(
        window=window,
        output_cap=output_cap,
        input_limit=input_limit,
        soft_threshold=int(input_limit * 0.85),
        hard_threshold=int(input_limit * 0.95),
        max_output_tokens=max_output,
        source=getattr(caps, "source", ""),
    )


def _positive(value: Any, default: int) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, int) and value > 0:
        return value
    return default


class TokenEstimator:
    """字符启发式估算 + 服务端 usage 反推比率校准。

    本地模型 tokenizer 不统一，tiktoken 近似对中文偏差很大。这里按 CJK 字符
    约 1 token、ASCII 约 1/4 token 计算，再用 usage.prompt_tokens 校准倍率。
    """

    def __init__(self, tools: Optional[Sequence[dict]] = None):
        self._ratio: Optional[float] = None
        self._tools_overhead = self.count_units(
            json.dumps(tools or [], ensure_ascii=False)
        )

    @staticmethod
    def count_units(text: str) -> float:
        """把字符串折算成「大致 token 数」。"""
        cjk = 0
        other = 0
        for ch in text:
            code = ord(ch)
            if 0x3400 <= code <= 0x9FFF or 0xF900 <= code <= 0xFAFF:
                cjk += 1
            elif code < 128:
                other += 1
            else:
                other += 2
        return cjk + other / 4

    def estimate(self, messages: Sequence[dict]) -> int:
        total = self._tools_overhead
        for message in messages:
            content = message.get("content")
            if isinstance(content, str):
                total += self.count_units(content)
            elif content is not None:
                total += self.count_units(json.dumps(content, ensure_ascii=False))

            reasoning = message.get("reasoning")
            if isinstance(reasoning, str):
                total += self.count_units(reasoning)

            tool_calls = message.get("tool_calls")
            if isinstance(tool_calls, list) and tool_calls:
                total += self.count_units(
                    json.dumps(tool_calls, ensure_ascii=False)
                )
            # role / name 等字段的固定开销
            total += 4
        return max(0, int(total * (self._ratio or 1.0)))

    def observe(self, prompt_tokens: Any, estimated: int) -> None:
        """用一次真实调用的 prompt_tokens 校准倍率。estimated 为调用前的快照。"""
        if not isinstance(prompt_tokens, int) or prompt_tokens <= 0:
            return
        if estimated <= 0:
            return
        ratio = max(0.5, min(3.0, prompt_tokens / estimated))
        if self._ratio is None:
            self._ratio = ratio
        else:
            self._ratio = 0.7 * self._ratio + 0.3 * ratio

    @property
    def ratio(self) -> Optional[float]:
        return self._ratio


def classify(budget: Budget, tokens: int) -> str:
    """按估算输入量分档：ok / soft / hard。"""
    if tokens >= budget.hard_threshold:
        return "hard"
    if tokens >= budget.soft_threshold:
        return "soft"
    return "ok"

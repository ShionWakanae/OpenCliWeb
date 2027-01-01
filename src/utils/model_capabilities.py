"""启动时一次性探测 LLM 服务端的上下文窗口。

设计约束：
- 只在各入口启动时探测一次，不做 TTL 缓存；
- 探测失败一律回落配置默认值，并写日志说明原因；
- 任何异常都不能让程序启动失败。
"""

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from utils.logger import logger
from utils.settings import settings

log = logger.log

DEFAULT_CONTEXT_WINDOW = 65536
PROBE_TIMEOUT = 2.0

MODEL_WINDOW_PATHS = (
    "max_model_len",
    "context_length",
    "max_context_length",
    "meta.n_ctx",
)
MODEL_OUTPUT_PATHS = (
    "limit.output",
    "meta.llamaswap.max_output_tokens",
)
PROPS_WINDOW_PATHS = (
    "default_generation_settings.n_ctx",
    "n_ctx",
    "context_limit",
    "context_window",
    "max_context_length",
)

Fetcher = Callable[[str, dict, float, dict | None], Any]


@dataclass
class ModelCapabilities:
    window: int
    output_cap: int | None = None
    source: str = ""
    tokenizer_mode: str = "heuristic"
    note: str = ""
    errors: list = field(default_factory=list)

    def context_tag(self) -> str:
        """简短英文来源标记，供 provider 日志行使用。"""
        if self.source.startswith("/"):
            endpoint = self.source.split(" →", 1)[0]
            return f"probed:{endpoint}"
        if "禁用" in self.source:
            return "configured"
        return "fallback"


def _origin(base_url: str) -> str:
    """从 OpenAI 兼容的 base_url 推出服务端根地址。"""
    url = (base_url or "").strip().rstrip("/")
    url = url.removesuffix("/v1")
    return url


def _dig(obj: Any, path: str) -> Any:
    cur = obj
    for part in path.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur


def _positive_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        number = value
    elif isinstance(value, str) and value.strip().isdigit():
        number = int(value.strip())
    else:
        return None
    if number <= 0 or number > 10_000_000:
        return None
    return number


def _first_positive(obj: Any, paths) -> tuple:
    for path in paths:
        value = _positive_int(_dig(obj, path))
        if value is not None:
            return value, path
    return None, None


def _error_text(exc: Exception) -> str:
    if isinstance(exc, HTTPError):
        return f"HTTP {exc.code}"
    if isinstance(exc, URLError):
        reason = getattr(exc, "reason", None)
        if isinstance(reason, TimeoutError):
            return "timeout"
        return str(reason) or "连接失败"
    if isinstance(exc, TimeoutError):
        return "timeout"
    return exc.__class__.__name__


def _fetch_json(url: str, headers: dict, timeout: float, payload=None) -> Any:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    all_headers = dict(headers)
    if data is not None:
        all_headers["Content-Type"] = "application/json"
    request = Request(
        url, data=data, headers=all_headers, method="POST" if data else "GET"
    )
    with urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8", errors="replace"))


def _select_model(payload: Any, model_name: str) -> dict:
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        return {}
    entries = [item for item in data if isinstance(item, dict)]
    for item in entries:
        if item.get("id") == model_name:
            return item
    for item in entries:
        if _first_positive(item, MODEL_WINDOW_PATHS)[0] is not None:
            return item
    return {}


def probe(
    base_url: str,
    api_key: str,
    model: str,
    probe_enabled: bool = True,
    fetcher: Fetcher | None = None,
) -> ModelCapabilities:
    """按优先级探测窗口大小；任何失败都静默降级。fetcher 可注入以便测试。"""
    fetcher = fetcher or _fetch_json
    errors = []

    if not probe_enabled:
        return ModelCapabilities(
            window=settings.llm_context_window,
            source="配置（探测已禁用）",
            errors=errors,
        )

    origin = _origin(base_url)
    if not origin:
        errors.append("LLM_API_BASE 为空")
        return ModelCapabilities(
            window=settings.llm_context_window,
            source="配置默认值",
            errors=errors,
        )

    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    # 1. OpenAI 兼容模型卡：vLLM / Strata / 新版 llama.cpp
    try:
        payload = fetcher(f"{origin}/v1/models", headers, PROBE_TIMEOUT, None)
        entry = _select_model(payload, model)
        window, path = _first_positive(entry, MODEL_WINDOW_PATHS)
        if window is not None:
            output_cap, _ = _first_positive(entry, MODEL_OUTPUT_PATHS)
            return ModelCapabilities(
                window=window,
                output_cap=output_cap,
                source=f"/v1/models → {path}",
                errors=errors,
            )
        errors.append("/v1/models: 未找到上下文字段")
    except Exception as e:  # noqa: BLE001
        errors.append(f"/v1/models: {_error_text(e)}")

    # 2. 服务端原生属性：llama.cpp /props、Strata /props
    try:
        payload = fetcher(f"{origin}/props", headers, PROBE_TIMEOUT, None)
        window, path = _first_positive(payload, PROPS_WINDOW_PATHS)
        if window is not None:
            mode = (
                "llama_cpp"
                if path == "default_generation_settings.n_ctx"
                else "heuristic"
            )
            result = ModelCapabilities(
                window=window,
                source=f"/props → {path}",
                tokenizer_mode=mode,
                errors=errors,
            )
            # 3. 旧版 llama.cpp 的 /props.n_ctx 曾返回模型默认值而非启动参数，
            #    若 /slots 给出不同值，以 /slots 为准。
            if path == "default_generation_settings.n_ctx":
                try:
                    slots_payload = fetcher(
                        f"{origin}/slots", headers, PROBE_TIMEOUT, None
                    )
                    slot_obj = slots_payload
                    if isinstance(slots_payload, dict):
                        slot_list = slots_payload.get("slots")
                        slot_obj = (
                            slot_list[0]
                            if isinstance(slot_list, list) and slot_list
                            else slots_payload
                        )
                    elif isinstance(slots_payload, list) and slots_payload:
                        slot_obj = slots_payload[0]
                    slot_window, _ = _first_positive(slot_obj, ("n_ctx",))
                    if slot_window is not None and slot_window != window:
                        result.window = slot_window
                        result.source = f"/slots → n_ctx（/props 报 {window}，已校正）"
                except Exception:  # noqa: BLE001, S110
                    pass
            return result
        errors.append("/props: 未找到上下文字段")
    except Exception as e:  # noqa: BLE001
        errors.append(f"/props: {_error_text(e)}")

    # 4. slots：llama.cpp / Strata
    try:
        payload = fetcher(f"{origin}/slots", headers, PROBE_TIMEOUT, None)
        slot_obj = payload
        if isinstance(payload, dict):
            slot_list = payload.get("slots")
            slot_obj = (
                slot_list[0] if isinstance(slot_list, list) and slot_list else payload
            )
        elif isinstance(payload, list) and payload:
            slot_obj = payload[0]
        window, path = _first_positive(slot_obj, ("n_ctx",))
        if window is not None:
            return ModelCapabilities(
                window=window,
                source=f"/slots → {path}",
                tokenizer_mode="llama_cpp",
                errors=errors,
            )
        errors.append("/slots: 未找到 n_ctx")
    except Exception as e:  # noqa: BLE001
        errors.append(f"/slots: {_error_text(e)}")

    # 5. Ollama 原生 /api/show：模型元数据里的 context_length
    try:
        payload = fetcher(
            f"{origin}/api/show",
            headers,
            PROBE_TIMEOUT,
            {"model": model},
        )
        info = payload.get("model_info") if isinstance(payload, dict) else None
        if isinstance(info, dict):
            architecture = info.get("general.architecture")
            candidates = []
            if isinstance(architecture, str) and architecture:
                candidates.append(f"{architecture}.context_length")
            candidates.extend(
                key
                for key in info
                if isinstance(key, str) and key.endswith(".context_length")
            )
            # model_info 的键是扁平的 "架构.context_length"，不能按点号拆成嵌套路径
            window, path = None, None
            for key in candidates:
                value = _positive_int(info.get(key))
                if value is not None:
                    window, path = value, key
                    break
            if window is not None:
                return ModelCapabilities(
                    window=window,
                    source=f"/api/show → {path}",
                    errors=errors,
                )
        errors.append("/api/show: 未找到 context_length")
    except Exception as e:  # noqa: BLE001
        errors.append(f"/api/show: {_error_text(e)}")

    return ModelCapabilities(
        window=settings.llm_context_window,
        source="配置默认值",
        errors=errors,
    )


_capabilities: ModelCapabilities | None = None


def initialize() -> ModelCapabilities:
    """各入口启动时调用一次：探测并缓存结果，日志由 provider 行统一输出。"""
    global _capabilities
    _capabilities = probe(
        settings.llm_api_base,
        settings.llm_api_key,
        settings.llm_model,
        probe_enabled=settings.llm_context_probe,
    )
    return _capabilities


def current() -> ModelCapabilities:
    """读取启动时探测结果；未初始化时兜底探测一次。"""
    if _capabilities is None:
        return initialize()
    return _capabilities

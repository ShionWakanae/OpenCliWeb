import threading
import time
import traceback

from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AsyncOpenAI,
    AuthenticationError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitError,
)

from opencli.IntelligentAgent import IntelligentCLIAgent
from opencli.OpenCLITool import OpenCLITool, execute_any_command
from utils import model_capabilities
from utils.browser_control import is_browser_running, launch_edge_minimized
from utils.logger import logger
from utils.opencli_doctor import (
    evaluate_doctor_output,
    find_legacy_disconnected_profile,
    find_recovery_profile,
    parse_doctor_envelope,
    parse_profile_list_envelope,
)
from utils.opencli_envelope import parse_envelope
from utils.settings import settings
from utils.version_text import clean_version, format_versions

log = logger.log


def get_error_message(e: Exception) -> str:
    # OpenAI SDK
    if hasattr(e, "body"):
        try:
            return e.body["error"]["message"]
        except Exception:  # noqa: BLE001, S110
            pass

    # requests
    if hasattr(e, "response"):
        try:
            data = e.response.json()
            if "error" in data:
                return data["error"]
        except Exception:  # noqa: BLE001, S110
            pass

    if str(e).strip() != "":
        return str(e)
    return f"{e.__class__.__module__}.{e.__class__.__name__}"


def friendly_llm_error(e: Exception) -> str:
    """把异常翻译成给用户看的中文提示；原始错误信息只写日志。

    只对可以确定原因的异常做具体提示，其余给通用的可重试提示，
    避免给用户一个错误的归因。
    """
    if isinstance(e, APITimeoutError):
        return "LLM 服务响应超时，请稍后重试；如持续超时，请检查模型服务状态。"
    if isinstance(e, APIConnectionError):
        return "无法连接 LLM 服务，请确认模型服务已启动，并检查 LLM_API_BASE 配置。"
    if isinstance(e, AuthenticationError):
        return "LLM 服务鉴权失败，请检查 LLM_API_KEY 配置后重试。"
    if isinstance(e, PermissionDeniedError):
        return "LLM 服务拒绝了本次访问（权限不足），请检查 API Key 权限。"
    if isinstance(e, NotFoundError):
        return "LLM 服务未找到对应的模型或接口，请检查 LLM_MODEL / LLM_API_BASE 配置。"
    if isinstance(e, RateLimitError):
        return "LLM 服务当前限流或额度不足，请稍后重试。"
    if isinstance(e, APIStatusError):
        return f"LLM 服务返回错误（HTTP {e.status_code}），详情请查看服务端控制台日志。"
    return "本次查询执行失败，请稍后重试；如持续失败，请查看服务端控制台日志。"


def create_agent(
    base_url="https://api.openai.com/v1",
    api_key="",
    model="gpt-4o-mini",
    opencli_profile=None,
    think=False,
    verbose=False,
    on_execute=None,
):
    client = AsyncOpenAI(api_key=api_key, base_url=base_url)
    tool = OpenCLITool(profile=opencli_profile, verbose=verbose, on_execute=on_execute)
    return IntelligentCLIAgent(
        client=client,
        model=model,
        opencli_tool=tool,
        think=think,
        verbose=verbose,
    )


class OpenCLIService:
    # opencli doctor 最多尝试次数；每次失败后执行一种恢复动作再重试
    MAX_DOCTOR_ATTEMPTS = 3

    def __init__(
        self,
    ):
        log("[Service] init...")
        # 致命错误不再抛出：记录为状态，由 stream_answer 以事件流优雅收尾。
        # 构造期抛异常会在 `service.stream_answer` 属性访问阶段就冒泡成 traceback，
        # 那时 stream_answer 内部的 try 还没生效，CLI / WebUI 都拦不住。
        self.fatal_error = None
        self._cli_tool = None

        # 先检查基础依赖，再构造 OpenCLITool（构造时内部就会跑 opencli --help
        # 抓站点列表）。顺序反过来时，没装 node/opencli 会被外层兜底成
        # “获取网站列表失败”，给用户的提示就不准确了。
        # check node.js version
        r = execute_any_command("node --version")
        if not r.success:
            log(r.error, False)
            log("[Service] node.js check failed, please install node.js >= 21", False)
            self.fatal_error = "未检测到 Node.js（需 >= 21），请先安装后重试。"
            return
        log(f"[Service] node.js version: {clean_version(r.stdout)}")

        # 只检查 opencli 是否可用，版本统一在 doctor 结果里打印一次
        r = execute_any_command(["opencli", "--version"])
        if not r.success:
            log(r.error, False)
            log(
                "[Service] opencli check failed, please 'npm install -g @jackwener/opencli'",
                False,
            )
            self.fatal_error = (
                "未安装 opencli，请先执行 npm install -g @jackwener/opencli 后重试。"
            )
            return

        try:
            self._cli_tool = OpenCLITool()
        except Exception as e:  # noqa: BLE001
            # 真实错误写日志；对话里给准确、可操作的提示
            print(traceback.format_exc())
            detail = get_error_message(e)
            log(f"[Service] failed to load opencli site list: {detail}", False)
            self.fatal_error = (
                "无法从 opencli 获取站点列表，请确认 opencli 安装完整"
                "（可手动执行 opencli --help 验证）后重试。"
            )
            return

        evaluation = None
        all_ok = False
        # 两种恢复动作各执行一次，避免对同一问题反复无效重试
        recovery = {"browser": False, "profile": False}

        for attempt in range(1, self.MAX_DOCTOR_ATTEMPTS + 1):
            evaluation, error, raw_output = self._run_doctor()

            if error is not None:
                # opencli 自身报错（如 ok:false 信封）
                self._handle_doctor_error(error)
                return

            if evaluation is None:
                log(
                    "[Service] opencli doctor output could not be parsed, please check!",
                    False,
                )
                self.fatal_error = "opencli doctor 输出无法解析，请检查 opencli 版本。"
                return

            # 三项检查：Daemon / Extension / Connectivity
            self._log_doctor_evaluation(evaluation)
            all_ok = evaluation.all_ok
            if all_ok or attempt == self.MAX_DOCTOR_ATTEMPTS:
                break

            # 每轮只做一种恢复动作：扩展未连接时优先拉起浏览器，其次切 profile
            if (
                self._extension_looks_disconnected(evaluation)
                and not recovery["browser"]
            ):
                recovery["browser"] = True
                self._try_launch_browser()
            elif not recovery["profile"]:
                recovery["profile"] = True
                self._try_recover_profile(evaluation, raw_output)

            self._wait_before_retry()

        if not all_ok:
            failed = ", ".join(evaluation.failed_checks) if evaluation else ""
            log(
                "[Service] opencli doctor validation failed"
                + (f": {failed}" if failed else ""),
                False,
            )
            if evaluation is not None:
                log(self._format_doctor_summary(evaluation), False)
            self.fatal_error = (
                f"环境自检未通过（{failed or 'doctor'}）：已尝试自动启动浏览器并重试，"
                "仍未就绪。请确认 Edge 已打开且 opencli 扩展已连接，然后重试。"
            )
            return

        log("[Service] opencli doctor passed")

    def _handle_doctor_error(self, error):
        log(f"[Service] opencli doctor failed: {error.get('message', '')}", False)
        code = error.get("code")
        if code:
            log(f"[Service] opencli doctor error code: {code}", False)
        hint = error.get("hint") or error.get("help")
        if hint:
            log(f"[Service] {hint}", False)
        log("[Service] opencli doctor failed, please check!", False)
        self.fatal_error = (
            f"opencli doctor 报错：{error.get('message', '未知错误')}。"
            "请按上方提示处理后重试。"
        )

    @staticmethod
    def _extension_looks_disconnected(evaluation) -> bool:
        """Daemon 正常但扩展/连通性失败：典型的浏览器没开或扩展没连。"""
        checks = evaluation.checks
        return bool(checks.get("Daemon")) and (
            not checks.get("Extension") or not checks.get("Connectivity")
        )

    def _try_launch_browser(self):
        if is_browser_running():
            log("[Service] browser process detected, skip auto-launch.")
            return
        log(
            "[Service] no browser process; launching Edge minimized and waiting for extension..."
        )
        if launch_edge_minimized():
            # 冷启动 + 扩展握手需要时间，额外缓冲一轮
            time.sleep(3)
        else:
            log("[Service] failed to launch Edge automatically.", False)

    def _try_recover_profile(self, evaluation, raw_output):
        profile_label = self._pick_recovery_profile(evaluation, raw_output)
        if not profile_label:
            return
        log(f"[Service] try use profile `{profile_label}` ...")
        r = self._cli_tool._execute_any_command(
            ["opencli", "profile", "use", profile_label]
        )
        if not r.success:
            detail = self._command_error(r)
            log(
                f"[Service] opencli profile use failed for `{profile_label}`: {detail}",
                False,
            )
            log(
                "[Service] recovery failed. Check that the profile alias/context ID is valid and that the OpenCLI daemon is running, then retry `opencli profile list`.",
                False,
            )
            return
        log(self._profile_use_summary(r.stdout))

    @staticmethod
    def _wait_before_retry():
        time.sleep(2)
        log("[Service] Let's wait a minute.")
        time.sleep(2)
        log("[Service] Not really one minute, I mean maybe a few seconds...")
        time.sleep(2)
        log("[Service] OK try again...")

    def _run_doctor(self):
        """执行 opencli doctor 并解析输出。

        返回 (evaluation, error, raw_output)：
          - evaluation: 解析出的自检结果（新版 JSON 信封 / 旧版文本）
          - error:     opencli 自身报错时的错误字典（ok:false 信封）
          - raw_output: 原始输出，供旧版文本解析兜底使用
        """
        r = self._cli_tool._execute_any_command("opencli doctor")
        raw_output = r.stdout or ""

        # opencli 2.x：失败信封(JSON)打在 stdout 上，stderr 可能为空，
        # 所以成败直接以信封结构为准，不依赖退出码。
        envelope_ok, _, envelope_error = parse_envelope(raw_output)
        if envelope_ok is False:
            return None, envelope_error, raw_output

        if not r.success:
            # 非信封的失败：退化到 doctor 的旧版解析
            _, error = parse_doctor_envelope(raw_output)
            if error is None:
                detail = (r.error or raw_output or "").strip()
                error = {"message": detail or "opencli doctor failed"}
            return None, error, raw_output

        evaluation, error = evaluate_doctor_output(raw_output)
        return evaluation, error, raw_output

    def _command_error(self, result) -> str:
        """取一条可读的错误描述。

        opencli 2.x 失败时把错误信封(JSON)打在 stdout 上，stderr 往往为空，
        而 CommandResult.error 已经是按信封结构解析出的人读文案，
        所以优先取 error，再退回 stderr / stdout。
        """
        return (result.error or result.stderr or result.stdout or "").strip()

    def _profile_use_summary(self, raw: str) -> str:
        """`opencli profile use` 成功后的可读摘要。

        新版 opencli 的成功输出也是 JSON 信封，直接打印原文不好读。
        """
        ok, data, _ = parse_envelope(raw)
        if ok and isinstance(data, dict):
            parts = [f"{key}: {value}" for key, value in data.items()]
            if parts:
                return " / ".join(parts)
        return (raw or "").strip() or "done"

    def _log_doctor_evaluation(self, evaluation):
        """打印 doctor 自检结果。

        OPENCLI 的 issues 已包含全部诊断文本（含各 flag 的修复指引），
        本处只做透传，不再把结构化 flag 二次翻译为简化警告，避免重复输出。
        只有 daemon / extension / connectivity 三项失败才会阻断启动。
        """
        for component, status in evaluation.checks.items():
            if status:
                log(f"[Service] opencli ✓ {component}: [green]OK[/]", False)
            else:
                log(f"[Service] opencli ✗ {component}: [red]FAILED[/]", False)

        details = evaluation.details

        version_text = format_versions(details)
        if version_text:
            log(f"[Service] opencli version: {version_text}", False)

        duration_ms = details.get("connectivityDurationMs")
        if duration_ms is not None and evaluation.checks.get("Connectivity"):
            log(f"[Service] opencli connectivity: {duration_ms}ms", False)

        # OPENCLI 的 issues 已包含每个 flag 对应的诊断文本与修复指引，
        # 直接透传即可；不要再用结构化 flag 生成简化警告，否则同一问题打印两次。
        for issue in evaluation.issues:
            log(f"[Service] opencli ⚠ {issue}", False)

    def _format_doctor_summary(self, evaluation) -> str:
        """doctor 未通过时的可读摘要。

        新版输出是 JSON，直接打印原文很难读，这里换成可读的摘要。
        """
        lines = []
        for component, status in evaluation.checks.items():
            lines.append(f"  {component:<13}: {'OK' if status else 'FAILED'}")

        details = evaluation.details
        version_text = format_versions(details)
        if version_text:
            lines.append(f"  {'version':<13}: {version_text}")

        for issue in evaluation.issues:
            lines.append(f"  issue         : {issue}")

        return "\n".join(lines)

    def _pick_recovery_profile(self, evaluation, raw_output):
        """挑一个用于恢复的 profile 名。

        - 新版 JSON 信封：`opencli profile use` 只是修改默认 profile 指向，
          不会拉起浏览器，所以应把默认指向一个**仍然在线**的 profile
          （对应 doctor 的 stale default / 多 profile 场景）。
        - 旧版文本格式：沿用旧行为，使用文本中提示的 profile 名。
        """
        if evaluation.source == "legacy":
            return find_legacy_disconnected_profile(raw_output)

        r = self._cli_tool._execute_any_command("opencli profile list")
        if not r.success:
            detail = self._command_error(r)
            log(
                f"[Service] opencli profile list failed: {detail}",
                False,
            )
            log(
                "[Service] Recovery cannot continue. Run `opencli profile list` manually and fix the reported error before restarting.",
                False,
            )
            return None

        profiles, error = parse_profile_list_envelope(r.stdout)
        if error is not None:
            message = error.get("message") or "unknown error"
            log(f"[Service] opencli profile list error: {message}", False)
            if error.get("code"):
                log(
                    f"[Service] opencli profile list error code: {error['code']}", False
                )
            if error.get("hint") or error.get("help"):
                log(f"[Service] {error.get('hint') or error.get('help')}", False)
            log(
                "[Service] Recovery cannot continue. Run `opencli profile list` manually and resolve the error before restarting.",
                False,
            )
            return None

        profile = find_recovery_profile(profiles)
        return profile.label if profile else None

    async def stream_answer(
        self,
        question,
        think=False,
        verbose=False,
    ):
        # 自检未通过：走正常事件流收尾，不抛异常、不打 traceback
        if self.fatal_error:
            yield {
                "type": "trace",
                "stage": "环境自检失败",
                "message": self.fatal_error,
                "timing": 0,
            }
            yield {"type": "token", "text": f"📛 {self.fatal_error}\n"}
            yield {
                "type": "status",
                "got_answer": False,
                "source": "error",
            }
            return

        # events = []

        # def on_execute(event):
        #     events.append(event)
        caps = model_capabilities.current()
        log(
            f"[Service] LLM: {settings.llm_api_base} | "
            f"ctx {caps.window} ({caps.context_tag()})",
            False,
        )

        total_start = time.perf_counter()
        first_token = False
        answer_start = total_start
        got_answer = False
        think_start = False
        think_end = False
        yield {
            "type": "trace",
            "stage": "开始",
            "message": "收到用户指令并开始处理……",
            "timing": 0,
        }
        debug_events = None
        try:
            agent = create_agent(
                base_url=settings.llm_api_base,
                api_key=settings.llm_api_key,
                model=settings.llm_model,
                think=think,
                verbose=verbose,
                # on_execute=on_execute,
            )
            async for event in agent.astream(question):
                if event["type"] == "token":
                    if event["text"]:
                        # handle <think></think> block as reasoning
                        if not think_start and "<think>" in event["text"].lower():
                            think_start = True
                        if think_start and not think_end:
                            event["type"] = "reasoning"
                            yield event
                            if "</think>" in event["text"].lower():
                                think_end = True
                            continue

                        got_answer = True
                        if not first_token:
                            first_token = True
                            answer_start = time.perf_counter()
                elif event["type"] == "tool":
                    # 工具调用，重置回答开始时间，适用于某些把推理过程输出到普通token中的模型。
                    answer_start = time.perf_counter()
                    got_answer = False
                elif event["type"] == "debug":
                    debug_events = event
                yield event

            # no token, no answer
            if not debug_events:
                if answer_start == total_start:
                    answer_start = time.perf_counter()

                query_ms = round((answer_start - total_start) * 1000, 2)
                llm_ms = round((time.perf_counter() - answer_start) * 1000, 2)
                total_ms = round((time.perf_counter() - total_start) * 1000, 2)

                yield {
                    "type": "debug",
                    "query_ms": query_ms,
                    "llm_ms": llm_ms,
                    "total_ms": total_ms,
                }

            yield {
                "type": "status",
                "got_answer": got_answer,
                "source": "opencli",
            }

        except Exception as e:  # noqa: BLE001
            # 真正的异常信息只写日志/控制台；对话里给用户可读、归因准确的提示
            error_message = get_error_message(e)
            print(traceback.format_exc())
            log(f"[Service] stream_answer failed: {error_message}", False)
            yield {
                "type": "trace",
                "stage": "异常",
                "message": "本次查询执行失败，详情已写入服务端日志",
                "timing": 0,
            }

            yield {
                "type": "token",
                "text": f"📛 {friendly_llm_error(e)}\n",
            }
            yield {
                "type": "status",
                "got_answer": False,
                "source": "error",
            }


class _LazyService:
    """首次访问时才创建真实服务，避免 import 模块就执行 doctor 校验 / 退出进程。

    初始化失败（fatal_error 非空）不是终态：环境修好后（例如打开浏览器、
    装上 opencli）再次 ensure() 会重新初始化并重新自检，不需要重启进程。
    """

    _instance = None
    _lock = threading.Lock()

    @staticmethod
    def _build():
        try:
            return OpenCLIService()
        except Exception as e:  # noqa: BLE001
            # 兜底：即使构造阶段出现意外错误，也转成事件流收尾而非 traceback
            fallback = OpenCLIService.__new__(OpenCLIService)
            fallback.fatal_error = (
                f"服务初始化失败：{get_error_message(e)}。请按上方提示处理后重试。"
            )
            return fallback

    def ensure(self):
        """返回可用服务；上次初始化失败（fatal_error）时重新初始化。

        doctor 自检可能耗时较长（含重试等待），WebUI 侧应放进线程调用，
        避免阻塞事件循环。
        """
        with _LazyService._lock:
            inst = _LazyService._instance
            if inst is not None and not getattr(inst, "fatal_error", None):
                return inst
            _LazyService._instance = self._build()
            return _LazyService._instance

    def __getattr__(self, name):
        # 普通属性访问只读取当前实例（没有就初始化一次），不主动重试：
        # 重试由 ensure() 负责，调用方可以把耗时初始化放到线程里。
        inst = _LazyService._instance
        if inst is None:
            inst = self.ensure()
        return getattr(inst, name)


service = _LazyService()

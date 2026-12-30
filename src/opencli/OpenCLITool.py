import json
import re
import shlex
import subprocess
import threading
import traceback
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from opencli.SiteAgent import SiteAgent
from utils.logger import logger
from utils.opencli_envelope import (
    describe_error,
    parse_envelope,
    parse_payload,
)

log = logger.log

# 以文件位置推导项目根，避免依赖启动时的当前工作目录
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


def _has_unsafe_cmd_metachar(cmdline: str) -> bool:
    """检查 list2cmdline 生成的命令行是否含会被引擎二次解析的元字符。

    - `& | < > ^`：仅在引号外才会被 cmd.exe 当作控制字符；
    - `%`：即使在引号内也会展开环境变量；
    - `\\r \\n`：会截断命令行。
    """
    in_quote = False
    for ch in cmdline:
        # cmd.exe 用 " 切换引号状态；\ 不转义引号（与 C runtime 不同）
        if ch == '"':
            in_quote = not in_quote
        elif (
            ch in ("\r", "\n", "%") or not in_quote and ch in ("&", "|", "<", ">", "^")
        ):
            return True
    return False


def _first_token(cmdline: str) -> str:
    """取命令行的第一个 token（仅用于站点名校验，不做完整解析）。"""
    parts = (cmdline or "").strip().split(None, 1)
    if not parts:
        return ""
    return parts[0].strip("\"'")


@dataclass
class CommandResult:
    success: bool
    stdout: str = ""
    stderr: str = ""
    data: Any = None
    data_format: str = ""
    command: str = ""
    error: str = ""
    # opencli 错误信封里的错误码 / 提示，便于上层按需使用
    error_code: str = ""
    error_hint: str = ""

    def to_dict(self):
        payload = self.data
        if payload is None:
            payload = self.stdout

        return {
            "success": self.success,
            "data": payload,
            "error": self.error,
            "command": self.command,
        }


def get_benchmark_data():
    """获取虚拟的B站测试基准数据"""
    test_path = PROJECT_ROOT / "data/test/bilibili_hot.yaml"
    if not test_path.exists():
        return "No data, No test file!"
    try:
        with open(test_path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
        if not data or len(data) == 0:
            return "No data, Empty file!"
        return yaml.safe_dump(data, allow_unicode=True, default_flow_style=False)
    except Exception as e:  # noqa: BLE001
        print(e)
        return "No data, Exception!"


def process_toutiao_data(data):
    """专门处理头条数据"""
    if isinstance(data, list):
        for item in data:
            if isinstance(item, dict) and "url" in item and "?" in item["url"]:
                # 清理 URL
                item["url"] = item["url"].split("?")[0]
    return data


def process_12306_trains_data(data):
    """专门处理12306火车数据"""
    # remove unnecessary fields
    fields = [
        "available",  # make llm confused if seat is available
    ]
    return remove_fields(data, fields)


def remove_fields(obj, fields_to_remove):
    """递归删除指定列表中的所有字段"""
    if isinstance(obj, dict):
        for field in fields_to_remove:
            if field in obj:
                del obj[field]
        for key, value in obj.items():
            obj[key] = remove_fields(value, fields_to_remove)
    elif isinstance(obj, list):
        for i, item in enumerate(obj):
            obj[i] = remove_fields(item, fields_to_remove)
    return obj


# def keep_fields(obj, fields_to_keep):
#     """递归只保留指定列表中的字段，删除其他字段"""
#     if isinstance(obj, dict):
#         fields_to_delete = [key for key in obj.keys() if key not in fields_to_keep]
#         for field in fields_to_delete:
#             del obj[field]
#         for key, value in obj.items():
#             obj[key] = keep_fields(value, fields_to_keep)
#     elif isinstance(obj, list):
#         for i, item in enumerate(obj):
#             obj[i] = keep_fields(item, fields_to_keep)
#     return obj


def reduce_site_help_field(data):
    if "commands" not in data:
        return data
    for item in data["commands"]:
        # remove empty positionals
        if (
            "positionals" in item
            and item["positionals"] is not None
            and len(item["positionals"]) == 0
        ):
            del item["positionals"]

        # shorten description
        if "description" in item:
            item["desc"] = item.pop("description")

        # shorten and remove empty command_options
        if "command_options" in item:
            item["options"] = item.pop("command_options")
            if item["options"] is not None and len(item["options"]) == 0:
                del item["options"]

        # use example if usage is shorter or missing
        if "usage" in item:
            example = item["usage"]
            if "example" in item:
                example = item["example"]
                example = example.removesuffix(" -f yaml")
            if len(item["usage"]) < len(example):
                item["usage"] = example
        elif "example" in item:
            example = item["example"]
            example = example.removesuffix(" -f yaml")
            item["usage"] = example

        # if usage ends with [options] but there are no options, remove it.
        if "options" not in item and item["usage"].endswith(" [options]"):
            item["usage"] = item["usage"][:-10]

    # remove unnecessary fields
    fields = [
        "site",  # one site help
        "browser_common_options",  # do not send browser common options
        "common_options",  # do not send common options
        "next",  # no next command
        "columns",  # no need to know detail
        "example",  # is transfered to usage
        "command",  # dup with usage and example
        "siteSession",  # no need to know detail
        "access",  # no need to know detail
        "domain",  # no need to know detail
        "browser",  # no need to know detail
        "positional",  # all positionals are positional
        "type",
        "defaultFormat",  # default output format, useless for llm
    ]
    return remove_fields(data, fields)


def execute_any_command(command, timeout=90, verbose=False):
    """执行任意命令（cmd /c ...），只做执行与错误解析，不依赖 OpenCLITool 实例。

    用于 node / opencli 可用性探测（此时 OpenCLITool 还没构造，不能先跑
    `opencli --help` 抓站点列表）。
    """
    args = command if isinstance(command, (list, tuple)) else shlex.split(command)
    cmd = [
        "cmd",
        "/c",
        *args,
    ]
    # 与 _execute_opencli_command 保持一致：参数里带空格/特殊字符时也要可读
    full_cmd = subprocess.list2cmdline(cmd)
    if _has_unsafe_cmd_metachar(full_cmd):
        return CommandResult(
            success=False,
            command=full_cmd,
            error="命令包含未转义的特殊字符（& | < > ^ % 等），已拒绝执行。",
        )

    try:
        if verbose:
            print("[npm]", cmd)

        result = subprocess.run(
            cmd,
            shell=False,
            capture_output=True,
            timeout=timeout,
            encoding="utf-8",
            text=True,
            check=False,
        )

        # opencli 2.x：失败信封(JSON)打在 stdout 上，stderr 恒为空，
        # 所以成败必须先看 JSON 信封结构，再看退出码。
        envelope_ok, _, envelope_error = parse_envelope(result.stdout)
        failed = envelope_ok is False or result.returncode != 0

        if failed:
            error, error_code, error_hint = describe_error(
                envelope_error,
                stdout=result.stdout,
                stderr=result.stderr,
                returncode=result.returncode,
            )
            return CommandResult(
                success=False,
                command=full_cmd,
                stdout=result.stdout,
                stderr=result.stderr,
                error=error,
                error_code=error_code,
                error_hint=error_hint,
            )

        data = None
        return CommandResult(
            success=True,
            command=full_cmd,
            stdout=result.stdout,
            stderr=result.stderr,
            data=data,
        )

    except subprocess.TimeoutExpired:
        return CommandResult(
            success=False,
            error=f"命令执行超时({timeout}s)",
        )

    except Exception as e:  # noqa: BLE001
        if verbose:
            print(traceback.format_exc())

        return CommandResult(
            success=False,
            error=str(e),
        )


class OpenCLITool:
    # 站点目录（站点列表 / 描述缓存 / prompt）与单次对话无关，进程内只构建一次：
    # 否则 WebUI 每问一个问题都要重跑一次 `opencli --help` 子进程（约 1–2 秒，
    # 还会在事件循环里同步阻塞）。构建失败不写缓存，下次构造会重试。
    # 注意：opencli 升级导致站点增减时，需要重启进程才会刷新。
    _catalog: tuple[list, dict, str] | None = None
    _catalog_lock = threading.Lock()

    def __init__(self, profile=None, verbose=False, timeout=90, on_execute=None):
        self.profile = profile
        self.verbose = verbose
        self.timeout = timeout
        self.on_execute = on_execute
        self.base_args = ["opencli"]
        if profile:
            self.base_args.extend(
                [
                    "--profile",
                    profile,
                ]
            )
        self.tools_called = defaultdict(int)
        self.tools_success = defaultdict(int)
        self._functions = {}
        self._schemas = {}
        self._site_agent = SiteAgent()
        self._register_all_tools()
        self._sites, self._sites_metadata, self.prompt = self._load_catalog()

    def _load_catalog(self):
        """返回 (sites, sites_metadata, prompt)，首次构建后进程内复用。"""
        cls = type(self)
        with cls._catalog_lock:
            if cls._catalog is None:
                sites = self._sites_list()
                metadata = self._load_sites_metadata(sites)
                prompt = ""
                for site in sites:
                    desc = metadata.get(site, {}).get("desc", "")
                    prompt += f"- {site}"
                    if desc:
                        prompt += f" ({desc})"
                    prompt += "\n"
                cls._catalog = (sites, metadata, prompt)
            return cls._catalog

    def _execute_any_command(
        self,
        command,
    ):
        return execute_any_command(
            command, timeout=self.timeout, verbose=self.verbose
        )

    def _execute_opencli_command(
        self,
        command,
        format_output="",
        result_trim: int | None = None,
    ):
        format_output = format_output.lower()
        args = command if isinstance(command, (list, tuple)) else shlex.split(command)
        cmd = ["cmd", "/c", *self.base_args, *args]
        command_text = command if isinstance(command, str) else " ".join(command)
        if (
            format_output
            and "-f " not in command_text
            and "--format " not in command_text
        ):
            cmd.extend(["-f", format_output])

        full_cmd = subprocess.list2cmdline(cmd)
        if _has_unsafe_cmd_metachar(full_cmd):
            return CommandResult(
                success=False,
                command=full_cmd,
                stdout="",
                stderr="",
                data=None,
                error="命令包含未转义的特殊字符（& | < > ^ % 等），已拒绝执行。",
                data_format=format_output,
            )
        if self.tools_success[f"{full_cmd} {result_trim}"] >= 1:
            return CommandResult(
                success=False,
                command=full_cmd,
                stdout="",
                stderr="",
                data=None,
                error="ok: false\nerror: duplicated cmd execution, please check previous result.",
                data_format=format_output,
            )

        if self.on_execute:
            self.on_execute(
                {
                    "type": "tool",
                    "message": command,
                    "stage": "execute",
                    "command": command,
                }
            )

        try:
            if self.verbose:
                log(f"[OpenCLI] {command}")

            result = subprocess.run(
                cmd,
                shell=False,
                capture_output=True,
                timeout=self.timeout,
                encoding="utf-8",
                text=True,
                check=False,
            )

            # opencli 2.x：失败信封(JSON)打在 stdout 上，stderr 恒为空；
            # 且失败时无论请求哪种 -f 格式，返回的都是 JSON 信封。
            # 因此成败判定必须先看 JSON 信封结构，再看退出码。
            envelope_ok, _, envelope_error = parse_envelope(result.stdout)
            failed = envelope_ok is False or result.returncode != 0

            if self.on_execute:
                self.on_execute(
                    {
                        "type": "tool",
                        "message": command,
                        "stage": "finished",
                        "command": command,
                        "success": not failed,
                    }
                )

            if failed:
                error, error_code, error_hint = describe_error(
                    envelope_error,
                    stdout=result.stdout,
                    stderr=result.stderr,
                    returncode=result.returncode,
                )

                # 12306 的历史特例：适配器把提示写在错误消息里，
                # 新版 opencli 会把它放进信封的 message 字段，所以两边都查。
                error_text = f"{error}\n{result.stderr}"
                if (
                    "opencli 12306" in full_cmd
                    and "queryByTrainNo returned non-JSON body" in error_text
                ):
                    return CommandResult(
                        success=False,
                        command=full_cmd,
                        stdout=result.stdout,
                        stderr=result.stderr,
                        error="ok: false\nerror: 未查询到结果, 请检查[TrainNo]是否正确!",
                        error_code=error_code,
                        error_hint=error_hint,
                    )

                return CommandResult(
                    success=False,
                    command=full_cmd,
                    stdout=result.stdout,
                    stderr=result.stderr,
                    error=error,
                    error_code=error_code,
                    error_hint=error_hint,
                )

            data = None
            if format_output and result.stdout.strip():
                try:
                    # parse_payload 会识别信封并解包 data，
                    # 非信封时按请求的 json / yaml 解析。
                    data = parse_payload(result.stdout, format_output)
                except Exception:  # noqa: BLE001
                    if self.verbose:
                        print(traceback.format_exc())

            self.tools_success[f"{full_cmd} {result_trim}"] += 1
            return CommandResult(
                success=True,
                command=full_cmd,
                stdout=result.stdout,
                stderr=result.stderr,
                data=data,
                data_format=format_output,
            )

        except subprocess.TimeoutExpired:
            return CommandResult(
                success=False,
                error=f"命令执行超时({self.timeout}s)",
            )

        except Exception as e:  # noqa: BLE001
            if self.verbose:
                print(traceback.format_exc())

            return CommandResult(
                success=False,
                error=str(e),
            )

    # list sites
    def _sites_list(self):
        r = self._execute_opencli_command(command="--help", format_output="yaml")
        if not r.success:
            log(r.error)
            raise ValueError(r.error or "获取网站列表失败!")
        if r.data and "site_adapters" in r.data and "sites" in r.data["site_adapters"]:
            data = r.data["site_adapters"]["sites"]
            # print(data)
            return data
        print(r)
        raise ValueError("获取网站列表失败!")

    def site_help_summary_source(self, site):
        data = self._functions["site_help"](site)
        result = []
        for cmd in data.get("commands", []):
            result.append(
                {
                    "name": cmd.get("name"),
                    "description": cmd.get("desc"),
                }
            )

        return result

    # maintain sites metadata
    def _load_sites_metadata(self, sites=None):
        if sites is None:
            sites = getattr(self, "_sites", [])
        cache_file = PROJECT_ROOT / "data/sites_metadata.json"
        # 创建目录
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        # 读取缓存
        cache = {}
        if cache_file.exists():
            try:
                with open(cache_file, "r", encoding="utf-8") as f:
                    cache = json.load(f)
            except Exception:  # noqa: BLE001
                if self.verbose:
                    print(traceback.format_exc())
                cache = {}

        active_sites = set()

        # 检查所有当前支持的 site
        for site in sites:
            active_sites.add(site)
            # cache命中
            if site in cache and cache[site].get("desc") != "":
                continue

            # cache未命中
            try:
                help_data = self.site_help_summary_source(site)
                desc = self._site_agent.generate_site_description(
                    site,
                    help_data,
                )
                cache[site] = {"desc": desc}
                log(f"[SiteMetadata] Added: {site}：{desc}")
            except Exception as e:  # noqa: BLE001
                log(f"[SiteMetadata] Failed: {site} ({e})")
                print(traceback.format_exc())
                cache[site] = {
                    "desc": "",
                }

        # 删除已失效site
        obsolete_sites = [site for site in cache if site not in active_sites]
        for site in obsolete_sites:
            del cache[site]
            log(f"[SiteMetadata] Removed: {site}")

        # 保存
        try:
            with open(cache_file, "w", encoding="utf-8") as f:
                json.dump(cache, f, ensure_ascii=False, indent=2)
        except Exception:  # noqa: BLE001
            if self.verbose:
                print(traceback.format_exc())

        return cache

    # register
    def register(self, *, name, description, schema, fn):
        self._functions[name] = fn
        self._schemas[name] = {
            "type": "function",
            "function": {
                "name": name,
                "description": description,
                "parameters": schema,
            },
        }

    # tools
    def _register_all_tools(self):

        # list cmds of one site
        def site_help(site):
            if site not in self._sites:
                return f"error: ({site}) is not a supported site name!"
            r = self._execute_opencli_command(f"{site} --help", format_output="yaml")
            if not r.success:
                return r.error or f"error: 获取 ({site}) 的命令帮助失败!"
            if r.data:
                data = r.data
                data = reduce_site_help_field(data)
                # print(data)
                return data

            return r.stdout

        self.register(
            name="site_help",
            description="""
输入：
网站名(site)

返回：
该网站(site)的全部命令(cmd)和参数
""",
            schema={
                "type": "object",
                "properties": {"site": {"type": "string"}},
                "required": ["site"],
            },
            fn=site_help,
        )

        # execute
        def cmd_exec(full_cmd, result_trim: int | None = None):
            # return get_benchmark_data()

            def extract_limit(full_cmd):
                pattern = r"--limit\s*(?:=\s*|\s+)(\d+)"
                match = re.search(pattern, full_cmd)
                return int(match.group(1)) if match else None

            try:
                result_trim = int(result_trim) if result_trim is not None else None
            except (TypeError, ValueError):
                result_trim = None

            if result_trim is None:
                result_trim = extract_limit(full_cmd)

            for p in (
                "opencli ",
                "cmd ",
                "cmd /c ",
            ):
                full_cmd = full_cmd.removeprefix(p)

            # 只允许执行站点列表内的网站命令；否则 opencli 的其它子命令
            # （browser eval / upload、profile use、daemon stop、adapter ...）
            # 也能通过 cmd_exec 执行，与「只能操作 site list 中的网站」的边界不符。
            site = _first_token(full_cmd)
            if site not in self._sites:
                log(f"[cmd_exec] 已拒绝非站点命令: {full_cmd!r}")
                return (
                    f"error: 只能执行站点列表中的网站命令，已拒绝 `{site or full_cmd}`。"
                    "请从 [site list] 中选择网站，并先用 site_help(site) 确认命令。"
                )

            r = self._execute_opencli_command(
                full_cmd, format_output="yaml", result_trim=result_trim
            )
            if not r.success:
                return r.error or "error: 命令执行失败, 请检查命令是否正确"
            if r.data:
                result = r.to_dict()
                try:
                    data = result["data"]
                    if result_trim and isinstance(
                        data,
                        list,
                    ):
                        data = data[:result_trim]
                    elif (
                        result_trim
                        and isinstance(
                            data,
                            dict,
                        )
                        and isinstance(
                            data.get("items"),
                            list,
                        )
                    ):
                        data["items"] = data["items"][:result_trim]

                    if "toutiao" in full_cmd:
                        data = process_toutiao_data(data)
                    if "12306 trains" in full_cmd:
                        data = process_12306_trains_data(data)

                    # remove unnecessary fields
                    fields = [
                        "image_url",  # no need
                    ]
                    result["data"] = remove_fields(data, fields)

                except Exception as e:  # noqa: BLE001
                    print(f"处理 result_trim 时出错: {e}")
                    if self.verbose:
                        print(traceback.format_exc())

                # print(result["data"])
                return result["data"]

            return r.stdout

        self.register(
            name="cmd_exec",
            description=(
                """
输入：

# 参数1: **full_cmd**
待执行的完整命令字符串(大小写敏感)

## 参数1组成: 
"网站名称 命令名称 positional1 positional2 ... --option1 值1 --option2 值2 ..."

## 参数1格式:
site cmd positional(s) --option(s) option_value

### 控制返回条数:
当完整命令的 option(s) 中包含 limit 时可用
作用是控制(增加/减少)接口返回的结果数量, 格式为 --limit ?? , 其中 ?? 为返回结果条数
比如:
默认返回20条, 但用户只希望看10条
默认返回50条, 但LLM希望取得尽可能多的条数用于判断, 于是扩大到100条


# 参数2: **result_trim**
需要减少最终返回条数时传入
当参数1的指令不支持--limit时，参数2可限制返回条数
没有必要限制条数时, 不要随意限制返回条数

例如：
result_trim = 10
"""
            ),
            schema={
                "type": "object",
                "properties": {
                    "full_cmd": {"type": "string"},
                    "result_trim": {"type": "integer"},
                },
                "required": ["full_cmd"],
            },
            fn=cmd_exec,
        )

    #         # date
    #         def today_date():
    #             return date.today().strftime("%Y-%m-%d")

    #         self.register(
    #             name="today_date",
    #             description=(
    #                 """
    # 获取当天日期

    # 返回：
    # 格式为 yyyy-mm-dd 的日期字符串
    # """
    #             ),
    #             schema={
    #                 "type": "object",
    #                 "properties": {},
    #             },
    #             fn=today_date,
    #         )

    # api
    def get_tools(self):
        return list(self._schemas.values())

    def execute(self, name, args):
        if name not in self._functions:
            raise RuntimeError(f"未知工具:{name}")

        return self._functions[name](**args)

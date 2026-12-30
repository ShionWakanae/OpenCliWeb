import asyncio
import datetime
import html
import json
import math
import re
import time
import traceback
from pathlib import Path

import markdown
from nicegui import app, background_tasks, context, ui
from rich import print

from services.opencli_service import service
from utils.charstrings import display_width, truncate_by_width_approx
from utils.logger import logger
from utils.model_capabilities import initialize as init_model_capabilities
from utils.settings import settings, version_num
from utils.web_auth import login_redirect

log = logger.log

# 以文件位置推导项目根，避免依赖启动时的当前工作目录
PROJECT_ROOT = Path(__file__).resolve().parent.parent


def get_speed_str(total_ms: float) -> str:
    if total_ms < 500:
        speed_str = "⚡"
    elif total_ms < 2000:
        speed_str = "🚀"
    elif total_ms < 5000:
        speed_str = "✈️"
    elif total_ms < 10000:
        speed_str = "🚅"
    elif total_ms < 20000:
        speed_str = "🚗"
    elif total_ms < 40000:
        speed_str = "🏃"
    elif total_ms < 60000:
        speed_str = "🚶"
    else:
        speed_str = "🐢"
    return speed_str


def logout():
    app.storage.user.clear()
    ui.navigate.to("/login")


app.add_static_files("/static/js", str(PROJECT_ROOT / "src/ui/js"))
app.add_static_files("/static/css", str(PROJECT_ROOT / "src/ui/css"))
app.add_static_files("/static/images", str(PROJECT_ROOT / "res"))


# 已渲染 HTML 的轻量消毒：拦截危险协议与事件属性，其余标签放行
_UNSAFE_URL_RE = re.compile(
    r'(?<![\w-])(?P<attr>href|src)\s*=\s*(?P<q>["\'])(?P<url>.*?)(?P=q)',
    re.IGNORECASE | re.DOTALL,
)
_EVENT_ATTR_RE = re.compile(
    r'\s+on[a-z]+\s*=\s*(["\']).*?\1',
    re.IGNORECASE | re.DOTALL,
)
# 旧历史里可能已存下未转义的危险标签，回放时一并移除
_UNSAFE_TAG_RE = re.compile(
    r"<\s*/?\s*(?:script|iframe|object|embed|link|meta|base|form)\b[^>]*>",
    re.IGNORECASE,
)


def _sanitize_rendered_html(rendered_html: str) -> str:
    """对渲染后的 HTML 消毒，仅拦截 XSS 向量，保留 Markdown 生成的标签。"""
    text = rendered_html or ""

    def replace_url(match):
        url = match.group("url")
        if re.match(r"^\s*(?:javascript|vbscript|data)\s*:", url, re.IGNORECASE):
            return f"{match.group('attr')}={match.group('q')}#{match.group('q')}"
        return match.group(0)

    text = _UNSAFE_URL_RE.sub(replace_url, text)
    text = _EVENT_ATTR_RE.sub("", text)
    return _UNSAFE_TAG_RE.sub("", text)


def render_markdown_html(md_str: str, class_name: str = "final-markdown") -> str:
    # 先转义原始输入，阻止站点数据 / LLM 输出里的原始 HTML 标签注入
    escaped = html.escape(md_str or "", quote=False)
    rendered_html = markdown.markdown(
        escaped,
        extensions=[
            "fenced_code",
            "tables",
            "nl2br",
            "extra",
            "sane_lists",
            "pymdownx.mark",
        ],
    )
    # 再对渲染结果消毒：Markdown 自身生成的 javascript:/data: 链接不会被转义挡住
    rendered_html = _sanitize_rendered_html(rendered_html)
    return f"""
            <div class="{class_name}">
                {rendered_html}
            </div>"""


def client_is_alive(client) -> bool:
    """client 是否仍连着浏览器。

    NiceGUI 在浏览器断开超过 reconnect_timeout 后会删除 client；后台任务
    若继续向已删除的 client 推 JS，会触发 "Client has been deleted but is
    still being used" 告警。element.update() 自带保护，run_javascript 没有。
    """
    if client is None:
        return False
    # is_deleted 属性在新版 NiceGUI 才有，旧版回落私有字段
    return not bool(getattr(client, "is_deleted", getattr(client, "_deleted", False)))


def run_client_js(client, code: str) -> None:
    if client_is_alive(client):
        client.run_javascript(code)


def auto_scroll_chat(client):
    run_client_js(client, "scrollToBottom()")


@ui.page("/")
def main():
    # 必须返回 Response 才会阻止页面构建；ui.navigate.to 不会中断页面函数
    redirect = login_redirect(app.storage.user)
    if redirect is not None:
        return redirect
    chat_history = app.storage.user.setdefault("chat_history", [])

    def clear_chat():
        chat_history.clear()
        chat_scroll.clear()
        clear_menu_item.disable()
        clear_menu_item.style("filter: grayscale(1);")
        clear_badge.set_text("0")
        clear_badge.set_background_color("gray")
        debug_panel.content = """
        <div class="debug-panel">
            waiting for data...
        </div>
        """
        debug_panel.update()

    def confirm_clear():
        with (
            ui.dialog().props("persistent") as dialog,
            ui.card().style(
                """
                width: 500px;
                max-width: 90vw;
                background: #313131;
                """
            ),
        ):
            ui.markdown("### 清空聊天记录")
            ui.label("确定清空聊天记录吗，目前清空后聊天记录就无法恢复了哦？")

            with ui.row().classes("w-full justify-end gap-2 mt-4"):
                ui.button("取消", on_click=dialog.close).props("flat icon='close'")
                ui.button(
                    "确定",
                    on_click=lambda: (
                        clear_chat(),
                        dialog.close(),
                    ),
                ).props("color=primary icon='check'")
        dialog.open()

    message_id = 0
    is_streaming = False
    # page
    ui.add_head_html("""
        <script>
        window.MathJax = {
        tex: {
            inlineMath: [['$', '$'], ['\\\\(', '\\\\)']]
        }
        };
        </script>
        <style>
        </style>
        """)
    ui.add_head_html("""
        <link rel="stylesheet" href="/static/css/app.css">
    """)
    ui.add_body_html("""
        <script src="https://cdn.jsdelivr.net/npm/mathjax@3/es5/tex-mml-chtml.js"></script>
    """)
    ui.add_body_html("""
        <script src="/static/js/chat_scroll.js"></script>
    """)

    ui.dark_mode(True)
    ui.colors(
        primary="#4f8cff",
        secondary="#2d2d2d",
        accent="#1f1f1f",
        dark="#111111",
    )

    def show_hide_debug_panel(show: bool):
        if show:
            right_column.style("display: block;")
            outer_container.style(remove="max-width: 960px;")
            outer_container.style("max-width: 1280px;")
        else:
            outer_container.style(remove="max-width: 1280px;")
            outer_container.style("max-width: 960px;")
            right_column.style("display: none;")

    def load_sites_data():
        """从JSON文件加载站点数据"""
        json_path = PROJECT_ROOT / "data/sites_metadata.json"
        if not json_path.exists():
            return None
        try:
            with open(json_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not data or len(data) == 0:
                return None
            return data
        except Exception:  # noqa: BLE001
            return None

    def create_spiral_layout(sites_data):
        """创建螺旋布局，使用相对定位"""
        if not sites_data:
            return

        items = [(key, data.get("desc", "")) for key, data in sites_data.items()]
        total = len(items)

        # 螺旋参数
        angle_step = 1060 / total  # 总角度均匀分布
        radius_step = 40  # 每圈半径增量
        start_radius = 350  # 起始半径

        for i, (site_key, description) in enumerate(items):
            # 计算角度和半径
            angle = i * angle_step
            radius = start_radius + (i / (total / 3)) * radius_step  # 约3圈螺旋

            radian = math.radians(angle)
            x = radius * math.cos(radian)
            y = radius * math.sin(radian) * 0.75 - 60

            # 创建标签
            star = (
                ui.label("✦")
                .classes("quick-star-dark")
                .style(f"""
                    left: calc(50% + {x}px);
                    top: calc(50% + {y}px);
                """)
            )

            # 添加 tooltip
            with star:
                ui.tooltip(f"帮助：[{site_key}] {description}。")

            # 点击事件
            star.on(
                "click",
                lambda e, q=f"帮我查询{site_key}有哪些命令": input_box.set_value(q),
            )

    # 主函数
    def create_site_explorer():
        """创建站点浏览器"""
        sites_data = load_sites_data()
        if not sites_data:
            return  # 没有数据就不创建
        create_spiral_layout(sites_data)

    with ui.column().classes(
        "w-full h-screen max-w-7xl mx-auto px-0 sm:px-2 py-1 gap-0 overflow-hidden"
    ):
        with ui.row().classes("w-full items-center justify-between mt-0 mb-0"):
            # =========================
            # 左侧整体区域，logo，标题，快捷提问
            # =========================
            with ui.row().classes("""
                items-center
                flex-1
                min-w-0
                no-wrap
                overflow-hidden
            """):
                # logo区域（固定宽度）
                with (
                    ui.row()
                    .classes("""
                        items-center
                        gap-0
                        mt-0
                        mb-0
                        ml-4
                        flex-shrink-0
                    """)
                    .style("width: 100px;")
                ):
                    ui.icon("tips_and_updates").props("size=medium")
                    ui.space()
                    ui.label("我的小助手").style("font-size: 16px; font-weight: 600;")

                # 快捷问题区域（桌面显示）
                with ui.row().classes("""
                    gt-sm
                    items-center
                    gap-5
                    ml-4
                    mr-4
                    no-wrap
                    overflow-x-auto
                    flex-1
                    min-w-0
                """):
                    quick_questions = [
                        "B站若苗瞬的文章",
                        "B站若苗瞬的动态时间线",
                        "携程上米易县的景点",
                        "Arxiv上Ivan Perov的论文",
                        "devto的最新文章",
                        "成都明天的天气",
                        "查询国旗法的信息",
                    ]

                    quick_buttons = []
                    for q in quick_questions:
                        quick_button = ui.button(
                            q, on_click=lambda msg=q: send_message(msg)
                        ).props("flat dense size=sm")
                        quick_buttons.append(quick_button)
                    switch_Think = ui.switch("推理")
                    switch_Think.set_value(False)
            # =========================
            # 右侧固定区域，版本号，菜单。
            # =========================
            with ui.row().classes("""
                items-center
                gap-2
                flex-shrink-0

                mr-2
            """):
                ui.label(f"ver {version_num}").style("""
                    font-size: 12px;
                    color: #888;
                """)

                with ui.button(icon="more_vert").props("flat round"):
                    clear_badge = ui.badge("0", color="gray").props("floating")
                    with ui.menu():
                        clear_menu_item = ui.menu_item(
                            "🧹 清空会话",
                            on_click=confirm_clear,
                        )
                        ui.separator()
                        ui.menu_item(
                            "🚪 退出登录",
                            on_click=logout,
                        )

        outer_container = (
            ui.row()
            .classes("w-full no-wrap outer-container")
            .style(
                """
                height: calc(100vh - 70px);
                max-width: 960px;
                margin: 0 auto;
                padding: 0px;
                gap: 0px;
                overflow: hidden;
                transition: height 0.3s ease;
                background: #313131;
                """
            )
        )
        with outer_container:
            # left
            left_column = ui.column().style(
                """
                position: relative;
                flex: 1;
                height: 100%;
                overflow: hidden;
                """
            )
            with left_column:
                (
                    ui.button(
                        icon="keyboard_arrow_down",
                        on_click=lambda: run_client_js(
                            context.client, "scrollToBottom()"
                        ),
                    )
                    .classes("scroll-to-bottom-btn")
                    .props("round")
                    .style("""
                        position: absolute;
                        bottom: 30px;
                        left: 50%;
                        transform: translateX(-50%);
                        z-index: 100;
                        opacity: 0.0;
                        transition: opacity 0.5s;
                    """)
                )

                # 空状态区域
                empty_state = (
                    ui.column()
                    .classes("empty-state items-center justify-center")
                    .style("""
                        position: absolute;
                        inset: 0;
                        z-index: 5;
                        pointer-events: none;
                        gap: 10px;
                        opacity: 1;
                        transition: opacity 0.25s ease;
                        transform: translateY(80px);
                    """)
                )

                with empty_state:
                    # 星云区域快捷提问
                    suggestions = [
                        # ring1
                        ("✦帮助", "我能查看哪些网站(sites)？", -20, -210),
                        ("✦B站", "B站的5条热门内容。", -110, -200),
                        ("✦抖音", "抖音的5条热门内容。", 80, -200),
                        ("✦reddit", "reddit的5条热门内容。", -170, -150),
                        ("✦头条", "今日头条前5条新闻。", 140, -150),
                        (
                            "✦dblp",
                            "dblp上搜索'attention is all you need'。",
                            -190,
                            -100,
                        ),
                        ("✦36氪", "36氪的5条热门内容。", 160, -100),
                        ("✦电影", "豆瓣上的5个热门电影。", -180, -45),
                        ("✦新浪", "新浪财经的前5个滚动新闻。", 150, -45),
                        ("✦py", "Python的生命周期支持情况。", -150, 0),
                        (
                            "✦车票",
                            "查查后天从成都到上海的火车。找到G字头、有二等座、最快的车次。查询那趟车的票价和停站详情。",
                            120,
                            0,
                        ),
                        # ring2
                        ("✦漏洞", "查查漏洞CVE-2026-2827。", -20, -275),
                        ("✦微博", "微博上的5条热门内容。", -160, -250),
                        ("✦知乎", "知乎上的5条热门内容。", 130, -250),
                        ("✦词典", "在dictionary上查询token。", -250, -195),
                        ("✦酒店", "携程上后天入住成都的酒店。", 220, -195),
                        ("✦u2b", "youtube上关于'Pump It Up'的5条内容。", -310, -100),
                        ("✦码云", "看看gitee推荐的前5个开源项目", 280, -100),
                        ("✦读书", "微信读书搜索红楼梦。", -300, -10),
                        ("✦搜索", "用雅虎搜索若苗瞬。", 270, -10),
                        ("✦npm", "npm里@jackwener/opencli的下载情况", -230, 65),
                        ("✦股票", "看看东方财富热股榜。", 200, 65),
                        # ring3
                        ("✦pixiv", "pixiv的每月插画排行。", -120, 120),
                        (
                            "✦活动",
                            "从明天开始，成都举办的 OPC 主题的线下/线上活动。",
                            90,
                            120,
                        ),
                    ]

                    with ui.element("div").classes("suggestion-cloud"):
                        create_site_explorer()
                        for text, question, x, y in suggestions:
                            star = (
                                ui.label(text)
                                .classes("quick-star")
                                .style(f"""
                                    left: calc(50% + {x}px);
                                    top: calc(50% + {y}px);
                                """)
                            )
                            with star:
                                ui.tooltip(f"示例：{question}")

                            star.on(
                                "click",
                                lambda e, q=question: input_box.set_value(q),
                            )

                    ui.image("/static/images/logo.png").style(
                        "width: 128px; height: 128px; opacity: 0.9;"
                    )

                    ui.label("我的小助手").style(
                        "font-size: 28px; font-weight: 700; color: #f0f0f0; letter-spacing: 1px; margin-top: 4px;"
                    )

                    ui.label("通过OpenCLI查询多方面内容").style("""
                        white-space: pre-line;
                        text-align: center;
                        line-height: 1.7;
                        font-size: 15px;
                        color: #9aa4b2;
                        max-width: 520px;
                    """)

                # chat area
                chat_scroll = (
                    ui.column()
                    .classes("w-full chat-area")
                    .style(
                        """
                        flex: 1;
                        overflow-y: auto;
                        background: #313131;
                        border: none;
                        border-radius: 8px;
                        padding: 12px;
                        margin: 0px;
                        """
                    )
                )
                with chat_scroll:
                    for item in chat_history:
                        if not item["confirm"]:
                            with (
                                ui.row().classes("w-full justify-end"),
                                ui.chat_message(
                                    sent=True,
                                    name="用户🧑",
                                    stamp=item.get("qtime", ""),
                                ).style("max-width: 85%;"),
                            ):
                                ui.markdown(item.get("question", ""))

                        with (
                            ui.column().classes("w-full items-start mt-0 mb-0"),
                            ui.chat_message(
                                sent=False,
                                name="🧠历史回复",
                            ).style("max-width: 95%;"),
                            ui.column().classes("w-full items-start mt-0 mb-0"),
                        ):
                            message_id += 1
                            # "trace": trace_message_ui.content,
                            with ui.expansion("执行过程").style(
                                "width: 100%; max-width: 100%; overflow-x: auto;"
                            ):
                                ui.html(
                                    _sanitize_rendered_html(item.get("trace", ""))
                                ).style("width: 100%;")
                            ui.html(
                                _sanitize_rendered_html(item.get("answer", ""))
                            ).props(f"id=assistant-msg{message_id}").style(
                                "width: 100%;"
                            )
                            run_client_js(
                                context.client,
                                f"""
                                    if (window.MathJax) {{
                                        const el = document.getElementById("assistant-msg{message_id}");
                                        MathJax.typesetPromise([el]);
                                    }}
                                    """,
                            )

                alen = len(chat_scroll.default_slot.children)
                clear_badge.set_text(f"{alen}")
                if alen == 0:
                    clear_badge.set_background_color("gray")
                    clear_menu_item.disable()
                    clear_menu_item.style("filter: grayscale(100%);")

                else:
                    clear_badge.set_background_color("red")
                    clear_menu_item.enable()
                    clear_menu_item.style("filter: none;")

            # right
            right_column = ui.column().style(
                """
                width: 24%;
                height: 100%;
                overflow: hidden;
                display: none;
            """
            )

            with right_column:
                # debug
                debug_panel = ui.html(
                    """
                    <div class="debug-panel">
                        暂无调试信息
                    </div>
                    """
                ).classes("w-full")

                debug_panel.style(
                    """
                    width: 100%;
                    border: 1px solid #3a3a3a;
                    border-radius: 8px;
                    padding: 8px;
                    height: 100%;
                    overflow-y: auto;
                    font-size: 12px;
                    background: #1b1b1b;
                    """
                )
        # input row
        with (
            ui.row()
            .classes("w-full justify-center no-wrap")
            .style("padding-top: 4px; padding-bottom: 28px;")
        ):
            with (
                ui.input(placeholder="请输入您的问题或想查询的内容...")
                .classes("chat-input")
                .props("clearable type=text inputmode=text enterkeyhint=send")
                .style("""
                    width: 100%;
                    max-width: 860px;
                    margin-left: 20px;
                    margin-right: 20px;
                """) as input_box,
                input_box.add_slot("append"),
            ):
                send_button = ui.button(
                    icon="send",
                ).props("flat round dense")

            @background_tasks.await_on_shutdown
            async def send_message(
                message=None,
                client=None,
            ):
                # 提前初始化：异常若发生在 UI 创建前，except/finally 仍需可用
                assistant_stage_spinner = None
                assistant_answer_spinner = None
                trace_message_ui = None
                assistant_message = None
                assistant_message_content = ""
                trace_message_content = ""
                nonlocal is_streaming
                if is_streaming:
                    return
                try:
                    if client is None:
                        client = context.client

                    if message is None:
                        message = (input_box.value or "").strip()

                    if not message:
                        return

                    is_streaming = True
                    input_box.value = ""
                    send_button.disable()
                    send_button.props("loading")
                    for quick_button in quick_buttons:
                        quick_button.disable()
                    clear_menu_item.disable()
                    clear_menu_item.style("filter: grayscale(1);")
                    clear_badge.set_text(f"{len(chat_scroll.default_slot.children)}")
                    clear_badge.set_background_color("gray")

                    input_box.disable()
                    print("=" * 60)
                    log(f"[Question] [bold bright_yellow]{message}[/]", False)
                    # reset status
                    debug_panel.content = """
                    <div class="debug-panel">
                        waiting for data...
                    </div>
                    """
                    debug_panel.update()
                    # messages
                    qtime = f"🕐{datetime.datetime.now().strftime('%H:%M:%S')}"
                    with chat_scroll:
                        # 用户消息：右边
                        with (
                            ui.row().classes("w-full justify-end"),
                            ui.chat_message(
                                sent=True,
                                name="用户🧑",
                                stamp=qtime,
                            ).style("max-width: 85%;"),
                        ):
                            ui.markdown(message)

                        # 助理消息
                        with ui.column().classes("w-full items-start mt-0 mb-0"):
                            llm_msg = ui.chat_message(
                                sent=False,
                                name="✨智能助理",
                            ).style("max-width: 95%;")

                            with (
                                llm_msg,
                                ui.column().classes("w-full items-start mt-0 mb-0"),
                            ):
                                assistant_stage_spinner = ui.spinner(
                                    "dots", size="md"
                                ).classes("mt-0 mb-0")
                                assistant_answer_spinner = ui.spinner(
                                    "facebook", size="md"
                                ).classes("mt-0 mb-0")
                                assistant_answer_spinner.set_visibility(False)
                                trace_expansion = ui.expansion("执行中……").style(
                                    "width: 100%; max-width: 100%; overflow-x: auto;"
                                )
                                trace_expansion.open()
                                with trace_expansion:
                                    trace_message_ui = ui.html().style("width: 100%;")
                                nonlocal message_id
                                message_id += 1
                                assistant_message = (
                                    ui.html("")
                                    .props(f"id=assistant-msg{message_id}")
                                    .style("width: 100%;")
                                )
                                auto_scroll_chat(client)

                    # state
                    got_answer = False
                    timing = {}
                    # consume
                    accumulated = ""
                    last_flush = time.monotonic()
                    accumulated_reasoning = ""
                    model_name = ""
                    prompt_tokens = 0
                    completion_tokens = 0
                    trace_message_content = ""
                    assistant_message_content = ""

                    first_token = False
                    first_reasoning = False
                    # 首次（或上次自检失败后重试）初始化含 doctor 自检，放进线程执行，
                    # 避免同步阻塞 NiceGUI 事件循环把整个页面卡住
                    await asyncio.to_thread(service.ensure)
                    async for event in service.stream_answer(
                        message, think=switch_Think.value
                    ):
                        if event is None:
                            break

                        # token
                        if event["type"] == "token":
                            if len(accumulated_reasoning) > 0:
                                trace_message_content += accumulated_reasoning
                                accumulated_reasoning = ""
                                trace_message_ui.content = render_markdown_html(
                                    trace_message_content
                                )
                                trace_message_ui.update()
                                auto_scroll_chat(client)
                            if not first_token:
                                log("Streaming...")
                                first_token = True
                            if (
                                assistant_stage_spinner
                                and assistant_stage_spinner.visible
                            ):
                                assistant_stage_spinner.set_visibility(False)
                            if (
                                assistant_answer_spinner
                                and not assistant_answer_spinner.visible
                            ):
                                assistant_answer_spinner.set_visibility(True)
                            accumulated += event["text"]
                            # still need a len limit, for a very long answer without newline
                            if (
                                "\n" in accumulated
                                or "。" in accumulated
                                or len(accumulated) > 150
                            ):
                                # throttle: only flush if >=200ms since the last
                                # flush, otherwise keep accumulating for the next trigger
                                now = time.monotonic()
                                if now - last_flush >= 0.2:
                                    assistant_message_content += accumulated
                                    accumulated = ""
                                    assistant_message.content = render_markdown_html(
                                        assistant_message_content
                                    )
                                    assistant_message.update()
                                    auto_scroll_chat(client)
                                    last_flush = now

                        elif event["type"] == "reasoning":
                            if len(accumulated) > 0:
                                assistant_message_content += accumulated
                                accumulated = ""
                                assistant_message.content = render_markdown_html(
                                    assistant_message_content
                                )
                                assistant_message.update()
                                auto_scroll_chat(client)
                            if not first_reasoning:
                                log("Reasoning...")
                                first_reasoning = True
                            accumulated_reasoning += event["text"]
                            if (
                                "\n" in accumulated_reasoning
                                or len(accumulated_reasoning) > 150
                            ):
                                trace_message_content += accumulated_reasoning
                                accumulated_reasoning = ""
                                trace_message_ui.content = render_markdown_html(
                                    trace_message_content
                                )
                                trace_message_ui.update()
                                auto_scroll_chat(client)

                        elif event["type"] == "usage":
                            if not model_name:
                                model_name = event["model"]
                            prompt_tokens += int(event["usage"]["prompt_tokens"])
                            completion_tokens += int(
                                event["usage"]["completion_tokens"]
                            )

                        elif event["type"] == "trace":
                            trace_stage = event["stage"]
                            trace_message = event["message"]
                            trace_timing = event["timing"]
                            msg_str = f"- **[{trace_stage}]** {trace_message}"
                            log_str = f"[{trace_stage}] {trace_message}"
                            timing_str = (
                                "" if not trace_timing else f" ({trace_timing}ms)"
                            )
                            log(log_str)
                            if (
                                len(trace_message_content) > 0
                                and trace_message_content[-1] != "\n"
                            ):
                                trace_message_content += "\n"
                            trace_message_content += f"{msg_str}{timing_str}\n"
                            assistant_message.content = ""
                            trace_message_ui.content = render_markdown_html(
                                trace_message_content
                            )
                            assistant_message.update()
                            trace_message_ui.update()
                            auto_scroll_chat(client)

                        elif event["type"] == "tool":
                            if (
                                assistant_stage_spinner
                                and not assistant_stage_spinner.visible
                            ):
                                assistant_stage_spinner.set_visibility(True)
                            if (
                                assistant_answer_spinner
                                and assistant_answer_spinner.visible
                            ):
                                assistant_answer_spinner.set_visibility(False)
                            trace_message_content += assistant_message_content + (
                                accumulated + "\n\n" if accumulated else ""
                            )
                            assistant_message_content = ""
                            accumulated = ""
                            tool_name = event.get("tool_name")
                            kwargs = event.get("kwargs")
                            stage = event.get("stage")
                            text_content = event.get("text_content")
                            text_len = event.get("text_len")
                            if text_len > 0:
                                text_content = f"({text_len}) {text_content}"
                            text_content = text_content.replace("\\n", "")
                            text_content = " ".join(text_content.split())
                            text_content_with_format = text_content
                            if stage == "→" and kwargs:
                                stage = f"{stage} {kwargs}"

                            prefix = f"- **[工具]** {tool_name} {stage}"
                            log_prefix = f"[工具] {tool_name} {stage}"
                            if text_content:
                                text_content_with_format = (
                                    f" [bold bright_blue]{text_content}[/]"
                                )
                                text_content = (
                                    f" `{truncate_by_width_approx(text_content, 50)}...`"
                                    if display_width(text_content) > 50
                                    else f" `{text_content}`"
                                )
                                if stage != "→":
                                    text_content_with_format = (
                                        f"{truncate_by_width_approx(text_content_with_format, 140)}..."
                                        if display_width(text_content_with_format) > 140
                                        else f"{text_content_with_format}"
                                    )
                                    count = text_content_with_format.count("'")
                                    if count % 2 == 1:
                                        text_content_with_format += "'"

                            log(f"{log_prefix}{text_content_with_format}")
                            if (
                                len(trace_message_content) > 0
                                and trace_message_content[-1] != "\n"
                            ):
                                trace_message_content += "\n"
                            trace_message_content += f"{prefix}{text_content}" + "\n"
                            assistant_message.content = ""
                            trace_message_ui.content = render_markdown_html(
                                trace_message_content
                            )
                            assistant_message.update()
                            trace_message_ui.update()
                            auto_scroll_chat(client)

                        # debug
                        elif event["type"] == "debug":
                            timing = event
                            debug_panel.update()

                        # status
                        elif event["type"] == "status":
                            got_answer = event["got_answer"]

                    if accumulated:
                        assistant_message_content += accumulated
                    if assistant_answer_spinner:
                        assistant_answer_spinner.set_visibility(False)
                    if assistant_stage_spinner:
                        assistant_stage_spinner.set_visibility(False)
                    trace_code_end = (
                        "```"
                        if trace_message_content and trace_message_content[-1] == "\n"
                        else "\n```"
                    )
                    trace_message_ui.content = render_markdown_html(
                        f"```markdown\n{trace_message_content}{trace_code_end}"
                    )
                    trace_expansion.text = "执行过程"
                    trace_expansion.close()
                    trace_message_ui.update()
                    auto_scroll_chat(client)

                    streaming_s = round(timing.get("llm_ms", 0) / 1000, 2)
                    if got_answer:
                        log("Answer completed")
                    else:
                        log("No answer...")
                    log(
                        f"Retrieval: {timing.get('query_ms', 0)} ms, Answers: {timing.get('llm_ms', 0)} ms, Total: {timing.get('total_ms', 0)} ms",
                        False,
                    )
                    tps = (
                        0
                        if streaming_s == 0
                        else round(int(completion_tokens) / streaming_s, 2)
                    )
                    log(
                        f"Tokens in: {prompt_tokens}, Tokens out: {completion_tokens}, <[bold bright_green]{model_name}[/]>"
                        + f" <{tps} tokens/s>",
                        False,
                    )
                    print()

                    # fallback：错误提示（📛 开头）已经给出可读原因时，不再追加通用的道歉语
                    if not got_answer and "📛" not in assistant_message_content:
                        assistant_message_content += (
                            "\n对不起，我不知道哪里出了问题，无法完成你的要求……"
                        )

                    atime = f"🕐{datetime.datetime.now().strftime('%H:%M:%S')}"
                    total_ms = timing.get("total_ms", 0)
                    speed_str = get_speed_str(float(total_ms))
                    if model_name:
                        source_hint = f"🌐{model_name}"
                    else:
                        source_hint = ""
                    footer = f"""
                        <br>
                        <div style="text-align:right; font-size:12px; color:#888888 !important;">
                        {source_hint}&nbsp;&nbsp;&nbsp;&nbsp;{speed_str}{logger.format_duration(total_ms)}&nbsp;&nbsp;&nbsp;{atime}
                        </div>
                    """
                    assistant_message.content = (
                        render_markdown_html(assistant_message_content) + footer
                    )
                    assistant_message.update()
                    run_client_js(
                        client,
                        f"""
                    if (window.MathJax) {{
                        const el = document.getElementById("assistant-msg{message_id}");
                        MathJax.typesetPromise([el]);
                    }}
                    """,
                    )

                    history_item = {
                        "question": message,
                        "qtime": qtime,
                        "trace": trace_message_ui.content,
                        "answer": assistant_message.content,
                        "atime": atime,
                        "confirm": False,
                    }
                    chat_history.append(history_item)

                except Exception as e:  # noqa: BLE001
                    log(e)
                    print(traceback.format_exc())
                    assistant_message_content += f"  \n  \n  `📛出现了错误：{e}`！"
                    atime = f"🕐{datetime.datetime.now().strftime('%H:%M:%S')}"
                    if assistant_message:
                        assistant_message.content = render_markdown_html(
                            assistant_message_content
                        )
                        assistant_message.update()
                finally:
                    if assistant_stage_spinner:
                        assistant_stage_spinner.set_visibility(False)
                        assistant_stage_spinner.update()
                    if assistant_answer_spinner:
                        assistant_answer_spinner.set_visibility(False)
                        assistant_answer_spinner.update()
                    if client is not None:
                        auto_scroll_chat(client)
                    send_button.enable()
                    send_button.props(remove="loading")
                    for quick_button in quick_buttons:
                        quick_button.enable()
                    is_streaming = False
                    clear_menu_item.enable()
                    clear_menu_item.style("filter: none;")
                    clear_badge.set_text(f"{len(chat_scroll.default_slot.children)}")
                    clear_badge.set_background_color("red")
                    input_box.enable()

            # enter submit
            input_box.on(
                "keydown.enter",
                lambda e: send_message(),
            )
            send_button.on("click", send_message)


@ui.page("/login")
def login():
    ui.add_head_html("""
        <link rel="stylesheet" href="/static/css/app.css">
    """)
    if app.storage.user.get("authenticated", False):
        ui.navigate.to("/")
        return

    def try_login():
        # 非本机监听时禁止空凭据登录，避免认证被空表单绕过
        if not settings.local_only and not (username.value and password.value):
            ui.notify(
                "非本机访问必须输入 .env 中配置的用户名和密码",
                color="negative",
                position="center",
            )
            return
        if (
            username.value == settings.webui_username
            and password.value == settings.webui_password
        ):
            app.storage.user["authenticated"] = True
            ui.navigate.to("/")
        else:
            ui.notify("用户名或密码错误", color="negative", position="center")

    with (
        ui.column()
        .classes("absolute-center items-center w-80 gap-4")
        .style("""
        transform: translate(-50%, -30%);
    """)
    ):
        ui.image("/static/images/logo.png").style(
            "width: 128px; height: 128px; opacity: 0.9;"
        )
        ui.label("我的小助手").style("font-size:28px; font-weight:700;")

        username = (
            ui.input(placeholder="请输入用户名")
            .classes("chat-input w-full")
            .props("clearable")
        )
        password = (
            ui.input(
                placeholder="请输入密码",
                password=True,
                password_toggle_button=True,
            )
            .classes("chat-input w-full")
            .props("clearable")
        )
        password.on(
            "keydown.enter",
            lambda e: try_login(),
        )

        with password.add_slot("append"):
            ui.button(
                icon="login",
                on_click=try_login,
            ).props("flat round dense")


async def cleanup():
    print("准备关闭应用...")


app.on_shutdown(cleanup)

# 启动时探测一次 LLM 服务端上下文窗口，结果写入日志
init_model_capabilities()

# run app
try:
    ui.run(
        host=settings.host,
        port=settings.port,
        title="我的小助手",
        language="zh-CN",
        storage_secret=settings.storage_secret,
        reload=False,
        dark=True,
    )
except KeyboardInterrupt:
    print("应用程序已关闭.")

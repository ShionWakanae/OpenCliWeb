"""WebUI 登录守卫（纯函数，不依赖 NiceGUI，方便直接单测）。

NiceGUI 的页面函数只有在**返回** Response 时才会短路渲染（见 nicegui
page.py：``if isinstance(result, Response): return result``）。在页面函数里
调用 ``ui.navigate.to()`` 只是向已连接的浏览器塞一条跳转消息，页面本身仍会
完整构建并注册事件 handler 给未登录的 client。因此守卫必须返回
RedirectResponse，而不是调用 ui.navigate.to。
"""

from fastapi.responses import RedirectResponse


def login_redirect(storage_user, target: str = "/login") -> RedirectResponse | None:
    """未登录时返回跳转到登录页的响应；已登录返回 None。"""
    if storage_user.get("authenticated", False):
        return None
    return RedirectResponse(target)

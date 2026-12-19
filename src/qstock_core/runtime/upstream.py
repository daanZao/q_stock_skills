"""第三方上游库的运行时接缝（issue #242）：可选依赖懒加载与全局 socket 超时。

CLI 的市场采集适配器与 MCP 的基本面透传都要碰 akshare/baostock 这类不透传
timeout 的第三方封装，所以懒加载入口与 socket 超时守卫放在共享核心：两个
顶层包都经本模块进入上游，行为一致（不因入口不同而一个有超时、一个没有）。
"""

import socket

from qstock_core.domain.errors import FetchError

# 全局 socket 超时（issue #88，spec #86）：akshare 等第三方封装不透传 timeout，
# requests/urllib3 在 timeout=None 时回落到 socket 默认值；不设则上游连接
# 挂死可无限阻塞（2026-10-19 实测 backfill 进程 99 分钟仅 3.5s CPU）。
# 60s 不误伤 PG（本地毫秒级）与 baostock 一把抓（实测 ~20s）。
SOCKET_TIMEOUT_S = 60

socket.setdefaulttimeout(SOCKET_TIMEOUT_S)


def import_akshare():
    """akshare 懒加载（可选依赖 [sources]）：未安装时抛 FetchError。

    akshare 只在真实抓取路径用到，测试注入 fake 不触第三方库，故 import 推迟
    到调用点。akshare 适配器与 sina_adapter 共用此入口（issue #112）。
    """
    try:
        import akshare as ak  # type: ignore[import-untyped]
    except ImportError as e:
        raise FetchError("akshare 未安装：pip install qstock-mcp[sources]") from e
    return ak

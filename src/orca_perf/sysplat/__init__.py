"""平台适配层 —— 跨平台扩展的唯一接缝（本期 Windows，mac/linux 为骨架）。

设计规则：
- 业务层（runner/monitor/env 等）只依赖 base.PlatformAdapter 接口与 get() 工厂；
- 平台差异（冷缓存手段、页面锁定、GPU 采样、额外指纹项、CPU 亲和性）全部落在各平台实现里；
- 新增平台 = 新增一个 adapter 文件 + 在 get() 注册，不改任何业务代码。
"""
from __future__ import annotations

from orca_perf.sysplat.base import PlatformAdapter, get


def windows_adapter() -> "PlatformAdapter":
    from orca_perf.sysplat.windows import WindowsAdapter
    return WindowsAdapter()


def macos_adapter() -> "PlatformAdapter":
    from orca_perf.sysplat.mac import MacAdapter
    return MacAdapter()


def linux_adapter() -> "PlatformAdapter":
    from orca_perf.sysplat.linux import LinuxAdapter
    return LinuxAdapter()


# sys.platform 实际取值：win32 / darwin / linux / cygwin（注意不是 "windows"）
_REGISTRY = {
    "win32": windows_adapter,
    "cygwin": windows_adapter,
    "darwin": macos_adapter,
    "linux": linux_adapter,
}

__all__ = ["PlatformAdapter", "get", "_REGISTRY"]

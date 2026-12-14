"""所有者在新版界面里填的第三方服务密钥（GIPHY、语音转文字）：一个 0600 的文件。

存在 ``.vortoone/provider_keys.json``；整个 ``.vortoone`` 对 agent 的文件工具是敏感路径。
配了主密钥就加密存（docs/CREDENTIAL_ENCRYPTION.md）。
密钥从不回给界面。读不出来的记录如实报告为「无效」，下一次保存整个换掉。
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Callable, Dict, Tuple

from src.utils import secret_box
from src.utils.state_dir import state_dir

_FILE = "provider_keys.json"
_LOCK = threading.Lock()


def path(root: str) -> Path:
    return state_dir(root) / _FILE


def read(root: str) -> Tuple[Dict[str, Any], bool]:
    """全部记录，以及文件是否读得出来（加密的解不开也算读不出来）。"""
    try:
        data = secret_box.read_json(path(root))
    except (OSError, ValueError, secret_box.SecretBoxError):
        return {}, False
    if data is None:
        return {}, True
    return (data, True) if isinstance(data, dict) else ({}, False)


def update(root: str, change: Callable[[Dict[str, Any]], None]) -> None:
    """改记录并存回（0600，配了主密钥就加密）。加密的记录现在解不开就抛 SecretBoxError、不动文件：
    否则一份空记录会把还能用原来的钥匙解开的密钥冲掉。"""
    with _LOCK:
        try:
            data = secret_box.read_json(path(root))
        except (OSError, ValueError):
            data = None                                  # 明文坏了：照旧整个换掉
        change(data if isinstance(data, dict) else (data := {}))
        secret_box.write_json(path(root), data)

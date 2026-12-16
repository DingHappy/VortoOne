"""读过、校验过的状态文件不再重复解析（ADR-037 第 2 步第 2 项）。

成员登记和账号文件每个请求要读好几次，大头是 JSON 解析和校验，不是读盘。这里按**文件内容**记住上一次的结果：
- 每次照旧把整个文件读出来；字节和上次一模一样，才跳过解码、解析和校验，否则照常走一遍。
  按内容比，不按修改时间或 inode：别的进程原地改了文件、时间戳精度不够，都不会读到旧的。
- 每次给调用方的都是一份新的副本（从缓存的序列化结果还原），调用方改了它也影响不到缓存和别人。
- 解析或校验失败的不缓存，下次照样报错。

只缓存本进程自己解析出来的结果；序列化用的 pickle 字节只在内存里，不落盘、不跨进程。
"""

from __future__ import annotations

import pickle
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable, Dict, Tuple

_LIMIT = 32  # 最多记这么多个文件（测试里一个进程会建很多个家）
_ENTRIES: "OrderedDict[str, Tuple[bytes, bytes]]" = OrderedDict()
_GUARD = threading.Lock()


def load(path: Path, parse: Callable[[bytes], Dict[str, Any]]) -> Dict[str, Any]:
    """读 ``path`` 并交给 ``parse``（解码、解析、校验，失败就抛）；内容没变时直接还原上次的结果。"""
    raw = Path(path).read_bytes()
    key = str(path)
    with _GUARD:
        hit = _ENTRIES.get(key)
        if hit is not None and hit[0] == raw:
            _ENTRIES.move_to_end(key)
            blob = hit[1]
        else:
            blob = None
    if blob is not None:
        return pickle.loads(blob)
    value = parse(raw)
    blob = pickle.dumps(value, protocol=pickle.HIGHEST_PROTOCOL)
    with _GUARD:
        _ENTRIES[key] = (raw, blob)
        _ENTRIES.move_to_end(key)
        while len(_ENTRIES) > _LIMIT:
            _ENTRIES.popitem(last=False)
    return value


def clear() -> None:
    with _GUARD:
        _ENTRIES.clear()

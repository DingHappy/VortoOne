"""团队规模压测（ADR-037 第 1 步）：只测不改。

在临时目录里建一个有 N 个成员的家，用真实的领域代码（成员登记、账号会话、频道、频道历史）测：
- 状态文件大小（成员登记 ``space.json`` 与账号 ``accounts.json`` 各有上限）；
- 单次操作耗时：读登记、校验会话、列频道、读消息、发消息、带 @ 的消息、加入一个新成员；
- 并发：多个线程模拟同时在线的成员（同一进程，接近单个 uvicorn 进程的线程池），统计吞吐和延迟分位。

默认不经过 HTTP 层，所以结果是下限。加 ``--http`` 时另在同一个家上起一个真实的服务（``vortoone-runtime server``，
单个进程），用成员的登录 Cookie 走真实的接口：列频道、读 50 条消息、发消息，算上路由、鉴权中间件与序列化。

用法：
    python scripts/bench_team_scale.py                       # 默认 200 与 500 人
    python scripts/bench_team_scale.py --members 50 200 --threads 8 32 --seconds 10
    python scripts/bench_team_scale.py --http                # 再经 HTTP 测一遍并发
    python scripts/bench_team_scale.py --json out.json
"""

from __future__ import annotations

import argparse
import json
import os
import http.client
import random
import secrets
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.agents.principal import MEMBER, OWNER, Principal  # noqa: E402
from src.workflow.members.accounts import MemberAccounts  # noqa: E402
from src.workflow.members.channels import TeamChannels  # noqa: E402
from src.utils.ids import workspace_owner_id  # noqa: E402
from src.web.member_auth import MEMBER_COOKIE  # noqa: E402
from src.workflow.members.registry import MAX_MEMBERS, MemberRegistry  # noqa: E402

DEPARTMENTS = 10
PROJECT_CHANNELS = 20
PROJECT_SIZE = 15
SESSIONS_PER_ACCOUNT = 2
SEED_MESSAGES = 30


def _ms(seconds: float) -> float:
    return round(seconds * 1000, 2)


def _timed(fn: Callable[[], Any], repeat: int) -> Dict[str, float]:
    samples = []
    for _ in range(repeat):
        start = time.perf_counter()
        fn()
        samples.append(time.perf_counter() - start)
    samples.sort()
    return {"p50_ms": _ms(statistics.median(samples)), "p95_ms": _ms(samples[int(len(samples) * 0.95) - 1]),
            "max_ms": _ms(samples[-1])}


def _pct(samples: List[float], q: float) -> float:
    return _ms(samples[min(len(samples) - 1, int(len(samples) * q))]) if samples else 0.0


class Home:
    """一个有 N 个成员、部门频道和项目频道的临时家。"""

    def __init__(self, root: str, members: int):
        self.root = root
        # 和服务认的是同一个所有者：--http 时服务读的就是这个家
        self.owner = Principal(OWNER, workspace_owner_id(root), root)
        self.registry = MemberRegistry(root)
        self.accounts = MemberAccounts(root)
        self.channels = TeamChannels(root, self.owner.id)
        self.members: List[Principal] = []
        self.tokens: Dict[str, str] = {}
        self.dept_of: Dict[str, int] = {}
        self.dept_channels: List[str] = []
        self.project_channels: List[str] = []
        self.join_ms: Dict[int, float] = {}
        self._build(members)

    def join_one(self, index: int, group: str, sealed: Dict[str, str]) -> Principal:
        _invitation, token = self.registry.invite(self.owner, groups=[group])
        member_id = self.registry.accept_invitation(token, f"成员{index}", email=f"m{index}@bench.test",
                                                    account=f"a_bench{index:07d}")
        self.accounts.create_sealed(f"m{index}@bench.test", f"成员{index}", sealed,
                                    account_id=f"a_bench{index:07d}", member_id=member_id)
        return Principal(MEMBER, member_id, self.root)

    def _build(self, count: int) -> None:
        groups = [self.registry.create_group(self.owner, f"部门{i}", items=("chat.create_channel",))
                  for i in range(DEPARTMENTS)]
        sealed = MemberAccounts.seal("bench-password-1")
        checkpoints = {count // 4, count // 2, count - 1}
        for index in range(count):
            dept = index % DEPARTMENTS
            start = time.perf_counter()
            person = self.join_one(index, groups[dept], sealed)
            if index in checkpoints:
                self.join_ms[index + 1] = _ms(time.perf_counter() - start)
            self.members.append(person)
            self.dept_of[person.id] = dept
            account = f"a_bench{index:07d}"
            for _ in range(SESSIONS_PER_ACCOUNT):
                self.tokens[person.id] = self.accounts.open_session(account)
        ids = [person.id for person in self.members]
        self.all_hands = self.channels.create(self.owner, "全员", "", "public", [], ids)["id"]
        for dept, group in enumerate(groups):
            people = [pid for pid in ids if self.dept_of[pid] == dept]
            self.dept_channels.append(
                self.channels.create(self.owner, f"部门{dept}", "", "private", [group], people)["id"])
        rng = random.Random(7)
        for index in range(PROJECT_CHANNELS):
            people = rng.sample(ids, min(PROJECT_SIZE, len(ids)))
            self.project_channels.append(
                self.channels.create(self.owner, f"项目{index}", "", "private", [], people)["id"])
        for channel in [self.all_hands, *self.dept_channels, *self.project_channels]:
            for n in range(SEED_MESSAGES):
                self.channels.post(self.owner, channel, f"种子消息 {n}")

    def channels_of(self, person: Principal) -> List[str]:
        mine = [self.all_hands, self.dept_channels[self.dept_of[person.id]]]
        return mine


def single_ops(home: Home, repeat: int) -> Dict[str, Any]:
    member = home.members[len(home.members) // 2]
    token = home.tokens[member.id]
    dept = home.dept_channels[home.dept_of[member.id]]
    counter = iter(range(10 ** 9))
    sealed = MemberAccounts.seal("bench-password-2")
    group = next(gid for gid, g in home.registry.snapshot()["groups"].items() if g.get("name") == "部门0")
    extra = iter(range(len(home.members), MAX_MEMBERS + 1000))
    ops: Dict[str, Callable[[], Any]] = {
        "读成员登记（解析+校验）": home.registry._load,
        "校验会话": lambda: home.accounts.session(token),
        "列频道": lambda: home.channels.list(member),
        "读消息（全员频道 50 条）": lambda: home.channels.messages(member, home.all_hands, limit=50),
        "发消息（部门频道）": lambda: home.channels.post(member, dept, f"单测 {next(counter)}"),
        "发带 @ 的消息（全员频道）": lambda: home.channels.post(member, home.all_hands, f"@成员1 {next(counter)}"),
    }
    out = {name: _timed(fn, repeat) for name, fn in ops.items()}
    if len(home.members) < MAX_MEMBERS:
        out["加入一个新成员"] = _timed(lambda: home.join_one(next(extra), group, sealed),
                                       min(5, MAX_MEMBERS - len(home.members)))
    return out


def concurrent(home: Home, threads: int, seconds: float, write_ratio: float) -> Dict[str, Any]:
    stop = time.perf_counter() + seconds
    reads: List[float] = []
    writes: List[float] = []
    errors: List[str] = []
    lock = threading.Lock()

    def worker(seed: int) -> None:
        rng = random.Random(seed)
        local_r: List[float] = []
        local_w: List[float] = []
        while time.perf_counter() < stop:
            person = rng.choice(home.members)
            token = home.tokens[person.id]
            channel = rng.choice(home.channels_of(person))
            start = time.perf_counter()
            try:
                home.accounts.session(token)          # 每个请求都要先认会话
                if rng.random() < write_ratio:
                    home.channels.post(person, channel, "并发消息")
                    local_w.append(time.perf_counter() - start)
                elif rng.random() < 0.5:
                    home.channels.list(person)
                    local_r.append(time.perf_counter() - start)
                else:
                    home.channels.messages(person, channel, limit=50)
                    local_r.append(time.perf_counter() - start)
            except Exception as error:  # noqa: BLE001 - 记下来，压测不中断
                with lock:
                    errors.append(f"{type(error).__name__}: {error}")
        with lock:
            reads.extend(local_r)
            writes.extend(local_w)

    pool = [threading.Thread(target=worker, args=(i,)) for i in range(threads)]
    began = time.perf_counter()
    for thread in pool:
        thread.start()
    for thread in pool:
        thread.join()
    elapsed = time.perf_counter() - began
    reads.sort()
    writes.sort()
    total = len(reads) + len(writes)
    return {
        "threads": threads, "seconds": round(elapsed, 1), "ops_per_s": round(total / elapsed, 1),
        "read": {"n": len(reads), "p50_ms": _pct(reads, 0.5), "p95_ms": _pct(reads, 0.95), "p99_ms": _pct(reads, 0.99)},
        "write": {"n": len(writes), "p50_ms": _pct(writes, 0.5), "p95_ms": _pct(writes, 0.95),
                  "p99_ms": _pct(writes, 0.99)},
        "errors": len(errors), "first_error": errors[0] if errors else "",
    }


class Server:
    """在这个家上起一个真实的服务（单个进程），测完就停。"""

    def __init__(self, root: str):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.token = secrets.token_urlsafe(32)
        keep = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "PYTHONPATH")
        env = {name: os.environ[name] for name in keep if name in os.environ}
        env.update(VORTOONE_API_TOKEN=self.token, VORTOONE_TURN_DIGEST="0", PYTHONUNBUFFERED="1")
        self.log = open(Path(root) / "bench-server.log", "wb")
        self.process = subprocess.Popen(
            [sys.executable, "-m", "src.runtime_entry", "server", "--port", str(self.port)],
            cwd=root, env={**env, "PYTHONPATH": str(Path(__file__).resolve().parents[1])},
            stdout=self.log, stderr=subprocess.STDOUT)
        deadline = time.time() + 90
        while True:
            try:
                status, body = self.request("GET", "/api/app/me", bearer=True)
                if status == 200:
                    self.org = json.loads(body)["organizations"][0]["id"]
                    return
            except OSError:
                pass
            if self.process.poll() is not None or time.time() > deadline:
                self.stop()
                raise RuntimeError(f"服务没起来，日志在 {self.log.name}")
            time.sleep(0.3)

    def request(self, method: str, path: str, *, cookie: str = "", body: Any = None, bearer: bool = False,
                connection: http.client.HTTPConnection | None = None) -> tuple[int, bytes]:
        conn = connection or http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        headers = {"Origin": f"http://127.0.0.1:{self.port}"}
        if bearer:
            headers["Authorization"] = f"Bearer {self.token}"
        if cookie:
            headers["Cookie"] = f"{MEMBER_COOKIE}={cookie}"
        data = None if body is None else json.dumps(body).encode()
        if data is not None:
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=data, headers=headers)
        answer = conn.getresponse()
        payload = answer.read()
        if connection is None:
            conn.close()
        return answer.status, payload

    def stop(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.log.close()


def concurrent_http(home: Home, server: Server, threads: int, seconds: float, write_ratio: float) -> Dict[str, Any]:
    """和 concurrent 同样的混合负载，但每一步都是一个真实的 HTTP 请求（每个线程一条长连接）。"""
    base = f"/api/app/organizations/{server.org}"
    stop = time.perf_counter() + seconds
    reads: List[float] = []
    writes: List[float] = []
    errors: List[str] = []
    lock = threading.Lock()

    def worker(seed: int) -> None:
        rng = random.Random(seed)
        conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=60)
        local_r: List[float] = []
        local_w: List[float] = []
        while time.perf_counter() < stop:
            person = rng.choice(home.members)
            cookie = home.tokens[person.id]
            channel = rng.choice(home.channels_of(person))
            start = time.perf_counter()
            try:
                if rng.random() < write_ratio:
                    status, _ = server.request("POST", f"{base}/channels/{channel}/messages", cookie=cookie,
                                               body={"body": "并发消息"}, connection=conn)
                    bucket = local_w
                elif rng.random() < 0.5:
                    status, _ = server.request("GET", f"{base}/channels", cookie=cookie, connection=conn)
                    bucket = local_r
                else:
                    status, _ = server.request("GET", f"{base}/channels/{channel}/messages?limit=50", cookie=cookie,
                                               connection=conn)
                    bucket = local_r
                if status >= 400:
                    raise RuntimeError(f"HTTP {status}")
                bucket.append(time.perf_counter() - start)
            except Exception as error:  # noqa: BLE001 - 记下来，压测不中断
                with lock:
                    errors.append(f"{type(error).__name__}: {error}")
                conn.close()
                conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=60)
        conn.close()
        with lock:
            reads.extend(local_r)
            writes.extend(local_w)

    pool = [threading.Thread(target=worker, args=(i,)) for i in range(threads)]
    began = time.perf_counter()
    for thread in pool:
        thread.start()
    for thread in pool:
        thread.join()
    elapsed = time.perf_counter() - began
    reads.sort()
    writes.sort()
    total = len(reads) + len(writes)
    return {
        "threads": threads, "seconds": round(elapsed, 1), "ops_per_s": round(total / elapsed, 1),
        "read": {"n": len(reads), "p50_ms": _pct(reads, 0.5), "p95_ms": _pct(reads, 0.95), "p99_ms": _pct(reads, 0.99)},
        "write": {"n": len(writes), "p50_ms": _pct(writes, 0.5), "p95_ms": _pct(writes, 0.95),
                  "p99_ms": _pct(writes, 0.99)},
        "errors": len(errors), "first_error": errors[0] if errors else "",
    }


def run(members: int, threads: List[int], seconds: float, repeat: int, write_ratio: float,
        over_http: bool = False) -> Dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="vortoone-bench-") as root:
        began = time.perf_counter()
        home = Home(root, members)
        setup = time.perf_counter() - began
        members_dir = Path(root) / ".vortoone" / "members"
        sizes = {name: (members_dir / name).stat().st_size for name in ("space.json", "accounts.json")
                 if (members_dir / name).exists()}
        result = {
            "members": members, "setup_s": round(setup, 1), "join_ms_at": home.join_ms,
            "space_json_kb": round(sizes.get("space.json", 0) / 1024, 1), "space_json_cap_kb": 1024,
            "accounts_json_kb": round(sizes.get("accounts.json", 0) / 1024, 1), "accounts_json_cap_kb": 2048,
            "single": single_ops(home, repeat),
            "concurrent": [concurrent(home, t, seconds, write_ratio) for t in threads],
        }
        if over_http:
            server = Server(root)
            try:
                result["http"] = [concurrent_http(home, server, t, seconds, write_ratio) for t in threads]
            finally:
                server.stop()
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--members", type=int, nargs="+", default=[200, 500])
    parser.add_argument("--threads", type=int, nargs="+", default=[1, 8, 32])
    parser.add_argument("--seconds", type=float, default=10.0)
    parser.add_argument("--repeat", type=int, default=50)
    parser.add_argument("--write-ratio", type=float, default=0.2)
    parser.add_argument("--http", action="store_true", help="另起一个真实的服务，经 HTTP 再测一遍并发")
    parser.add_argument("--json", help="把结果另存为 JSON")
    args = parser.parse_args()
    for name in ("OPENAI_API_KEY", "VORTOONE_API_TOKEN"):
        os.environ.pop(name, None)
    results = []
    for count in args.members:
        if count > MAX_MEMBERS:
            print(f"跳过 {count}：超过成员上限 MAX_MEMBERS={MAX_MEMBERS}", file=sys.stderr)
            continue
        print(f"== {count} 人：准备中…", file=sys.stderr, flush=True)
        result = run(count, args.threads, args.seconds, args.repeat, args.write_ratio, args.http)
        results.append(result)
        print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
    if args.json:
        Path(args.json).write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

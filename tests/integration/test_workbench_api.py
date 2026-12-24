"""个人工具聚合空间 HTTP（19 条路由）与 /ws/workbench 端到端集成测试。"""

from __future__ import annotations

import base64
import pytest
from pathlib import Path
import subprocess
import sys

from fastapi.testclient import TestClient

from src.agents.backends.execution import ExecutionRef, ExecutionState, ExecutionUsage, new_run_id, process_instance
from src.agents.backends.tool_adapters import (
    PtyTerminalAdapter,
    ToolProbeInfo,
    ToolPromptContext,
    ToolTurnOutcome,
)
from src.sandbox import policy as sandbox_policy


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main", str(path)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(path), "config", "user.email", "dev@example.test"], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.name", "Dev"], check=True)
    (path / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(path), "add", "calc.py"], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-m", "init"], check=True, capture_output=True)
    return path


class _FakeCodingAdapter:
    tool_kind = "agent_cli"
    capabilities = frozenset({"structured_stream", "worktree", "resume"})

    def __init__(self, tool_id: str, name: str, *, edit_line: str = "    return a + b\n") -> None:
        self.tool_id = tool_id
        self.name = name
        self.vendor = "Fake"
        self._edit_line = edit_line
        self.prompts: list[str] = []

    def probe(self) -> ToolProbeInfo:
        return ToolProbeInfo(
            tool_id=self.tool_id,
            name=self.name,
            vendor=self.vendor,
            tool_kind="agent_cli",
            status="ready",
            binary_name=self.tool_id,
            binary_path="/usr/bin/true",
            capabilities=tuple(sorted(self.capabilities)),
            summary_zh="fake",
            summary_en="fake",
        )

    async def spawn_interactive_pty(self, **kwargs):
        raise AssertionError("not used in structured prompt test")

    async def run_prompt_turn(self, ctx: ToolPromptContext, *, on_output=None) -> ToolTurnOutcome:
        self.prompts.append(ctx.prompt)
        target = Path(ctx.cwd) / "calc.py"
        if target.exists():
            target.write_text("def add(a, b):\n" + self._edit_line, encoding="utf-8")
        return ToolTurnOutcome(
            ref=ExecutionRef(
                backend_id=self.tool_id,
                instance_id=process_instance(self.tool_id),
                run_id=new_run_id(),
                session_id=ctx.session_id,
            ),
            state=ExecutionState.FINISHED,
            text=f"{self.tool_id} updated calc.py",
            exit_code=0,
            native_session_id=f"ns_{self.tool_id}",
            usage=ExecutionUsage(input_tokens=50, output_tokens=20, cost_usd=0.001),
        )


def test_workbench_routes_enforce_auth_and_no_store(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VORTOONE_API_TOKEN", "wb-secret-token")
    monkeypatch.setenv("VORTOONE_WORKSPACE_SCOPE", "general")
    from src.web.server import app

    client = TestClient(app)
    try:
        assert client.get("/api/workbench/tools").status_code == 401
        res = client.get("/api/workbench/tools", headers={"Authorization": "Bearer wb-secret-token"})
        assert res.status_code == 200
        assert res.headers["cache-control"] == "no-store"
        assert any(item["tool_id"] == "builtin" for item in res.json()["tools"])
    finally:
        client.close()


@pytest.mark.usefixtures("isolated_personal_codex_git")
def test_workbench_end_to_end_desk_diff_annotations_handover_staging_and_ws(tmp_path, monkeypatch):
    state_root = tmp_path / "home"
    state_root.mkdir()
    repo = _init_repo(tmp_path / "repo")

    monkeypatch.chdir(state_root)
    monkeypatch.delenv("VORTOONE_API_TOKEN", raising=False)
    monkeypatch.delenv("VORTOCODE_API_TOKEN", raising=False)
    monkeypatch.setenv("VORTOONE_WORKSPACE_SCOPE", "general")
    monkeypatch.setenv("VORTOONE_SANDBOX", "off")
    monkeypatch.setattr(sandbox_policy, "shell_enabled", lambda: True)

    from src.web.routers.workbench import _service
    from src.web.server import app

    fake_claude = _FakeCodingAdapter("claude-code", "Claude Code", edit_line="    return a + b\n")
    fake_codex = _FakeCodingAdapter("codex", "Codex", edit_line="    return int(a + b)\n")

    client = TestClient(app)
    try:
        svc = _service(app)
        svc.registry.register(fake_claude)
        svc.registry.register(fake_codex)
        svc.registry.register(PtyTerminalAdapter("/bin/sh"))

        # 1. Tools & Quotas
        assert client.get("/api/workbench/tools").status_code == 200
        assert client.get("/api/workbench/quotas").status_code == 200

        # 2. Desk CRUD
        created = client.post(
            "/api/workbench/desks",
            json={"title": "修复 calc.py", "kind": "code", "repoRoot": str(repo)},
        )
        assert created.status_code == 200, created.text
        desk_id = created.json()["desk"]["id"]
        assert client.patch(f"/api/workbench/desks/{desk_id}", json={"title": "修复加法函数"}).status_code == 200
        assert len(client.get("/api/workbench/desks").json()["desks"]) == 1

        # 3. Create coding session in isolated worktree & send prompt
        s_resp = client.post(
            f"/api/workbench/desks/{desk_id}/sessions",
            json={"toolId": "claude-code", "title": "Claude #1", "createWorktree": True},
        )
        assert s_resp.status_code == 200, s_resp.text
        session = s_resp.json()["session"]
        sid = session["id"]
        assert session["worktree_path"] and session["worktree_branch"].startswith("vorto/wb-")

        p_resp = client.post(f"/api/workbench/sessions/{sid}/prompt", json={"text": "修一下 add 函数"})
        assert p_resp.status_code == 200 and p_resp.json()["state"] == "finished"
        detail = client.get(f"/api/workbench/sessions/{sid}").json()
        assert len(detail["events"]) >= 2

        # 4. Read structured Diff & add line annotation → send annotation back
        diff_resp = client.get(f"/api/workbench/sessions/{sid}/diff")
        assert diff_resp.status_code == 200
        files = diff_resp.json()["diff"]["files"]
        assert len(files) == 1 and files[0]["path"] == "calc.py"

        ann_resp = client.post(
            f"/api/workbench/sessions/{sid}/annotations",
            json={
                "filePath": "calc.py",
                "side": "new",
                "startLine": 2,
                "endLine": 2,
                "lineSnippet": "    return a + b",
                "comment": "请强转 int 防止浮点误差",
            },
        )
        assert ann_resp.status_code == 200
        ann_id = ann_resp.json()["annotation"]["id"]
        assert len(client.get(f"/api/workbench/sessions/{sid}/annotations").json()["annotations"]) == 1
        assert client.patch(f"/api/workbench/annotations/{ann_id}", json={"comment": "强转 int 并补单测"}).status_code == 200

        # Handover to Codex on the SAME worktree
        ho_resp = client.post(
            f"/api/workbench/sessions/{sid}/handover",
            json={"targetToolId": "codex", "note": "Claude 额度用完，Codex 接着做"},
        )
        assert ho_resp.status_code == 200
        codex_sid = ho_resp.json()["session"]["id"]
        assert ho_resp.json()["session"]["worktree_path"] == session["worktree_path"]

        # Send prompt with annotation to original session, then delete annotation
        p2 = client.post(
            f"/api/workbench/sessions/{sid}/prompt",
            json={"text": "按批注改", "annotationIds": [ann_id]},
        )
        assert p2.status_code == 200
        assert "强转 int 并补单测" in fake_claude.prompts[-1]
        assert client.delete(f"/api/workbench/annotations/{ann_id}").status_code == 204

        # 5. Generate StagingBundle with real verification command
        stg_resp = client.post(
            f"/api/workbench/desks/{desk_id}/staging",
            json={
                "sourceSessionId": codex_sid,
                "summary": "修复 add 减号 bug",
                "verifyCommand": f"{sys.executable} -c \"import calc; assert calc.add(2, 3) == 5; print('TEST_PASS')\"",
                "selectedItems": ["branch", "verify"],
            },
        )
        assert stg_resp.status_code == 200, stg_resp.text
        bundle = stg_resp.json()["bundle"]
        assert bundle["diff_stat"]["files"] == 1
        assert bundle["evidence"][0]["verdict"] == "passed"
        assert "TEST_PASS" in bundle["evidence"][0]["summary"]

        # 6. Terminal session + /ws/workbench live PTY I/O + pty-tail
        term_resp = client.post(
            f"/api/workbench/desks/{desk_id}/sessions",
            json={"toolId": "terminal", "title": "Shell", "createWorktree": False, "startPty": False},
        )
        assert term_resp.status_code == 200, term_resp.text
        term_sid = term_resp.json()["session"]["id"]

        with client.websocket_connect("/ws/workbench") as ws:
            ws.send_json({"op": "subscribe", "deskId": desk_id})
            sub = ws.receive_json()
            assert sub == {"event": "subscribed", "deskId": desk_id}

            ws.send_json(
                {
                    "op": "pty.input",
                    "sessionId": term_sid,
                    "dataB64": base64.b64encode(b"echo WS_PTY_HELLO; exit 0\n").decode("ascii"),
                }
            )
            ws.send_json({"op": "pty.resize", "sessionId": term_sid, "cols": 100, "rows": 30})
            collected = b""
            for _ in range(40):
                frame = ws.receive_json()
                if frame.get("event") == "pty.output" and frame.get("sessionId") == term_sid:
                    collected += base64.b64decode(frame["dataB64"])
                    if b"WS_PTY_HELLO" in collected:
                        break
            assert b"WS_PTY_HELLO" in collected

        tail = client.get(f"/api/workbench/sessions/{term_sid}/pty-tail")
        assert tail.status_code == 200
        assert b"WS_PTY_HELLO" in base64.b64decode(tail.json()["dataB64"])

        # 7. Stop & delete sessions + delete desk (cleanup worktrees)
        assert client.post(f"/api/workbench/sessions/{term_sid}/stop", json={"interruptOnly": False}).status_code == 200
        assert client.delete(f"/api/workbench/sessions/{term_sid}").status_code == 204
        assert client.delete(f"/api/workbench/sessions/{sid}").status_code == 204
        # 停止进程的 force 参数不授权丢弃未提交的工作成果。
        assert client.delete(f"/api/workbench/sessions/{codex_sid}?cleanupWorktree=true").status_code == 409
        desk_url = f"/api/workbench/desks/{desk_id}?cleanupWorktrees=true"
        assert client.delete(desk_url).status_code == 409
        assert client.delete(desk_url + "&force=true").status_code == 409
        assert client.get(f"/api/workbench/sessions/{codex_sid}").status_code == 200
        assert (Path(session["worktree_path"]) / "calc.py").exists()
        assert client.delete(desk_url + "&discardChanges=true").status_code == 204
        assert not Path(session["worktree_path"]).exists()
        # 主仓库始终未受污染
        assert "return a - b" in (repo / "calc.py").read_text(encoding="utf-8")
    finally:
        client.close()

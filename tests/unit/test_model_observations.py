"""Per-round model usage records on delegated tasks: real accounting, never a guessed bill."""
import asyncio
import json

import pytest

from tests.tool_authorization import approve_fixture
from src.agents.delegation import build_research_tools
from src.llm.client import LLMClient, LLMConfig, _account, new_usage, usage_meter
from src.llm.observations import observation_scope, summarize
from src.llm.providers import request_target_view, reset_cache
from src.workflow.tasks.collaboration import CollaborationService
from src.workflow.tasks.errors import CollaborationConflict


@pytest.fixture(autouse=True)
def setup(monkeypatch):
    monkeypatch.setenv("OPENAI_API_BASE", "https://models.example.test/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-model-key")
    monkeypatch.setenv("DEFAULT_MODEL", "small")
    monkeypatch.setenv("VORTOONE_MODEL_ROLES", "research=default:small")
    monkeypatch.setenv("VORTOONE_MODEL_PRICES", json.dumps({
        "default:small": {"input_per_million": 1, "output_per_million": 2, "currency": "CNY"}}))
    reset_cache()
    yield
    reset_cache()


def submitted(service, *, exact=True):
    task = service.create("分析示例模块", acceptance=["说明入口"], task_type="analysis")
    service.start(task.id, 1)
    config = LLMConfig(model="small")
    service.record_model_target(task.id, 1, request_target_view(LLMClient(config)))
    with observation_scope() as bucket:
        _account([{"content": "输入"}], "入口为 main", {"prompt_tokens": 100, "completion_tokens": 20} if exact else None,
                 model="small", config=config)
    metrics = {**summarize(bucket, 100, "read", complete=True), "task_type": "analysis"}
    return service.finish(task.id, 1, "入口为 main", model_observation=metrics)


@pytest.mark.asyncio
async def test_real_worker_accounting_rounds_and_parent_acceptance(tmp_path, monkeypatch):
    calls = []
    async def chat(self, messages, **kwargs):
        calls.append(self.config.model)
        _account(messages, "入口为 main", {"prompt_tokens": 100, "completion_tokens": 20}, model=self.config.model, config=self.config)
        return {"content": "入口为 main"}
    monkeypatch.setattr(LLMClient, "chat", chat)
    service = CollaborationService(str(tmp_path), "owner")
    by = {t.name: t for t in build_research_tools(str(tmp_path), collaboration=service, confirm=lambda _m: approve_fixture(_m))}
    first = json.loads(await by["task"].handler({"description": "说明入口", "acceptance": ["说明入口"], "task_type": "analysis"}))
    assert first["model_observations"][0]["tokens"] == 120
    assert first["model_observations"][0]["cost_estimate"] == pytest.approx(.00014)
    service.review(first["task_id"], 1, "rework", "补充说明")
    await by["task_followup"].handler({"task_id": first["task_id"], "round": 1, "message": "补充说明"})
    service.review(first["task_id"], 2, "accept", "核对完成")
    records = service.get(first["task_id"]).collaboration["model_observations"]
    assert [(r["round"], r["review"]) for r in records] == [(1, "rework_requested"), (2, "accepted")]
    assert all(r["target"]["model"] == "small" and r["billing_verified"] is False for r in records)
    assert calls == ["small", "small"]
    assert "synthetic-model-key" not in json.dumps(service.get(first["task_id"]).to_dict())
    # The decision layer built on these records is gone; the view no longer offers it.
    assert "model_assessment" not in first and "model_comparison" not in first
    assert not {"task_model_profiles", "task_model_assess"} & set(by)


def test_missing_usage_and_unknown_provider_price_remain_unknown(tmp_path, monkeypatch):
    monkeypatch.setenv("VORTOONE_MODEL_PRICES", "{}")
    service = CollaborationService(str(tmp_path), "owner")
    task = submitted(service, exact=False)
    observation = task.collaboration["model_observations"][0]
    assert observation["cost_estimate"] is None and observation["components"][0]["estimated_calls"] == 1
    assert summarize({}, 1, "read", complete=False)["tokens"] is None


@pytest.mark.asyncio
async def test_parallel_worker_observation_scopes_do_not_cross_count_or_break_budget():
    budget = new_usage()
    async def worker(n):
        with observation_scope() as meter:
            await asyncio.sleep(0)
            _account([], "", {"prompt_tokens": n, "completion_tokens": 1}, model="small", config=LLMConfig(model="small"))
        return summarize(meter, 1, "read", complete=True)["tokens"]
    with usage_meter(budget):
        assert await asyncio.gather(worker(10), worker(20)) == [11, 21]
    assert budget["total_tokens"] == 32


@pytest.mark.asyncio
async def test_failed_worker_keeps_partial_usage_and_never_claims_zero_bill(tmp_path, monkeypatch):
    async def chat(self, messages, **kwargs):
        _account(messages, "前半段", {"prompt_tokens": 100, "completion_tokens": 20}, model=self.config.model, config=self.config)
        raise RuntimeError("下一步失败")
    monkeypatch.setattr(LLMClient, "chat", chat)
    service = CollaborationService(str(tmp_path), "owner")
    by = {t.name: t for t in build_research_tools(str(tmp_path), collaboration=service, confirm=lambda _m: approve_fixture(_m))}
    result = json.loads(await by["task"].handler({"description": "分析入口"}))
    assert result["status"] == "failed"
    metrics = result["model_observations"][0]
    assert metrics["tokens"] == 120 and metrics["cost_estimate"] is None
    assert metrics["components"][0]["cost_estimate"] > 0 and metrics["usage_evidence"] == "partial_or_unknown"


def test_invalid_prices_do_not_become_free_and_price_snapshots_survive_config_changes(monkeypatch):
    with observation_scope() as bucket:
        _account([], "", {"prompt_tokens": 100, "completion_tokens": 20}, model="small", config=LLMClient(LLMConfig(model="small")).config)
    first = summarize(bucket, 1, "read", complete=True)
    monkeypatch.setenv("VORTOONE_MODEL_PRICES", '{"default:small":{"currency":"USD","input_per_million":true,"output_per_million":0}}')
    assert summarize(bucket, 1, "read", complete=True)["cost_estimate"] is None
    assert first["components"][0]["tariff"]["currency"] == "CNY"


def test_blocked_worker_retains_spent_tokens_before_answer(tmp_path):
    service = CollaborationService(str(tmp_path), "owner")
    task = service.create("分析示例", dispatch={"source": "api"})
    service.start(task.id, 1)
    config = LLMClient(LLMConfig(model="small")).config
    service.record_model_target(task.id, 1, request_target_view(LLMClient(config)))
    with observation_scope() as bucket:
        _account([], "", {"prompt_tokens": 10, "completion_tokens": 2}, model="small", config=config)
    service.ask_question(task.id, 1, "请选择目标模块")
    service.record_model_progress(task.id, 1, {**summarize(bucket, 50, "read", complete=False), "task_type": "analysis"})
    record = service.get(task.id).collaboration["model_observations"][0]
    assert record["tokens"] == 12 and record["status"] == "blocked" and record["usage_evidence"] == "partial_or_unknown"
    with pytest.raises(CollaborationConflict): service.record_model_progress(task.id, 1, summarize(bucket, 50, "read", complete=False))


def test_keyless_default_loopback_has_a_secret_free_target_identity(monkeypatch):
    monkeypatch.setenv("OPENAI_API_BASE", "http://127.0.0.1:9123/v1")
    monkeypatch.delenv("OPENAI_API_KEY")
    target = request_target_view(LLMClient())
    assert target == {"provider": "default", "model": "small", "evidence": "selected_request_target"}

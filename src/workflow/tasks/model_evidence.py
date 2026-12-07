"""Per-round model usage records on the original task ledger."""
from __future__ import annotations

import json

from src.workflow.tasks.errors import CollaborationConflict

TASK_TYPES = {"analysis", "coding", "review", "documentation", "translation", "extraction"}


def observation(task, metrics: dict) -> dict:
    # Only assembled telemetry enters here, never a model's self-reported bill.
    if (not isinstance(metrics, dict) or metrics.get("category") not in {"read", "dev"}
            or metrics.get("task_type", "analysis") not in TASK_TYPES
            or type(metrics.get("elapsed_ms")) is not int or metrics["elapsed_ms"] < 0
            or metrics.get("usage_evidence") not in {"accounted_responses", "partial_or_unknown"}
            or not isinstance(metrics.get("components"), list) or len(metrics["components"]) > 32):
        raise CollaborationConflict("模型用量记录无效")
    # JSON round-trip prevents mutable counters from leaking into the ledger.
    clean = json.loads(json.dumps(metrics, allow_nan=False))
    clean.update(round=task.collaboration["round"], target=task.collaboration.get("model_target"),
                 status=task.status, review=task.collaboration["review"])
    return clean


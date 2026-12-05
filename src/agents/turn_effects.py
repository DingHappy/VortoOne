"""A host-owned checkpoint before a turn can perform an external or durable action."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass


class TurnEffectFenceError(RuntimeError):
    """The action was blocked because the host could not record it safely."""

    def __init__(self) -> None:
        super().__init__("无法保存回合状态，已阻止本次操作。")


@dataclass
class _EffectGuard:
    before_effect: Callable[[], None]
    failed: bool = False


_guard: ContextVar[_EffectGuard | None] = ContextVar("turn_effect_guard", default=None)


@contextmanager
def guard_turn_effects(before_effect: Callable[[], None]) -> Iterator[None]:
    """Share one checkpoint and its failure state with child tasks of this turn."""
    token = _guard.set(_EffectGuard(before_effect))
    try:
        yield
    finally:
        _guard.reset(token)


def fence_turn_effect() -> None:
    """Stop before the action if its checkpoint fails, including later parallel calls."""
    guard = _guard.get()
    if guard is None:
        return
    if guard.failed:
        raise TurnEffectFenceError()
    try:
        guard.before_effect()
    except TurnEffectFenceError:
        guard.failed = True
        raise
    except Exception as error:
        guard.failed = True
        raise TurnEffectFenceError() from error

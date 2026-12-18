"""baostock 正常协议动作的区间节流（#225，ADR 0019）。

2026-12-03 用户接受默认 50–888ms 并直接启用；长期安全性、TPS 和最小
间隔仍待验证。固定值只是 min=max 的特例，异常重试不使用本策略。
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field

DEFAULT_MIN_MS = 50
DEFAULT_MAX_MS = 888
DEFAULT_SEED = 0
ALGORITHM_VERSION = "uniform_v1"


@dataclass(frozen=True)
class ThrottlePolicy:
    min_ms: int
    max_ms: int
    seed: int
    _random: random.Random = field(init=False, compare=False, repr=False)

    def __post_init__(self) -> None:
        if (
            isinstance(self.min_ms, bool) or not isinstance(self.min_ms, int)
            or isinstance(self.max_ms, bool) or not isinstance(self.max_ms, int)
        ):
            raise ValueError("节流边界必须是整数毫秒")
        if not 0 < self.min_ms <= self.max_ms:
            raise ValueError("节流边界必须满足 0 < min_ms <= max_ms")
        if isinstance(self.seed, bool) or not isinstance(self.seed, int):
            raise ValueError("节流 seed 必须是整数")
        object.__setattr__(self, "_random", random.Random(self.seed))

    def next_interval_s(self) -> float:
        return self._random.uniform(self.min_ms, self.max_ms) / 1000.0

    def to_dict(self) -> dict:
        return {
            "algorithm": ALGORITHM_VERSION,
            "min_ms": self.min_ms,
            "max_ms": self.max_ms,
            "seed": self.seed,
        }

    @classmethod
    def from_dict(cls, payload: dict) -> "ThrottlePolicy":
        if payload.get("algorithm") != ALGORITHM_VERSION:
            raise ValueError(f"未知节流算法: {payload.get('algorithm')}")
        return cls(
            min_ms=payload["min_ms"],
            max_ms=payload["max_ms"],
            seed=payload["seed"],
        )

    @classmethod
    def fixed(cls, seconds: float, *, seed: int = DEFAULT_SEED) -> "ThrottlePolicy":
        milliseconds = round(seconds * 1000)
        return cls(min_ms=milliseconds, max_ms=milliseconds, seed=seed)

    @classmethod
    def default(cls, *, seed: int = DEFAULT_SEED) -> "ThrottlePolicy":
        return cls(min_ms=DEFAULT_MIN_MS, max_ms=DEFAULT_MAX_MS, seed=seed)

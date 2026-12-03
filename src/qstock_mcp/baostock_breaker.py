"""跨命令复用的连续连接失败计数（#225，ADR 0019）。"""

from dataclasses import dataclass


@dataclass
class ConnectionFailureBreaker:
    threshold: int = 3
    failures: int = 0

    def response(self) -> None:
        self.failures = 0

    def fail(self) -> None:
        self.failures += 1

    @property
    def tripped(self) -> bool:
        return self.failures >= self.threshold

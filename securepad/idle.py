"""무입력 시간 측정 (화면과 분리해 테스트 가능)."""
from __future__ import annotations

import time
from collections.abc import Callable


class IdleTimer:
    def __init__(self, timeout_seconds: float, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self.timeout_seconds = timeout_seconds
        self._last = clock()

    def touch(self) -> None:
        self._last = self._clock()

    def expired(self) -> bool:
        return self._clock() - self._last >= self.timeout_seconds

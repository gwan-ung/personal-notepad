"""비밀 정보가 없는 평문 설정 파일."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path

LOCK_MINUTES_RANGE = (1, 120)
CLIPBOARD_SECONDS_RANGE = (5, 600)


@dataclass
class Settings:
    lock_minutes: int = 10
    clipboard_seconds: int = 30

    def validated(self) -> Settings:
        lo, hi = LOCK_MINUTES_RANGE
        clo, chi = CLIPBOARD_SECONDS_RANGE
        if not (lo <= self.lock_minutes <= hi):
            raise ValueError(f"자동 잠금 시간은 {lo}~{hi}분 사이여야 합니다")
        if not (clo <= self.clipboard_seconds <= chi):
            raise ValueError(f"클립보드 삭제 시간은 {clo}~{chi}초 사이여야 합니다")
        return self


def load(path: Path) -> Settings:
    """파일이 없거나 값이 잘못되면 기본값을 쓴다."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return Settings(
            lock_minutes=int(data["lock_minutes"]),
            clipboard_seconds=int(data["clipboard_seconds"]),
        ).validated()
    except (OSError, ValueError, KeyError, TypeError):
        return Settings()


def save(path: Path, settings: Settings) -> None:
    settings.validated()
    path.write_text(json.dumps(asdict(settings), indent=2), encoding="utf-8")

"""클립보드 보호·무입력 타이머·설정 로직 단위 테스트."""
from __future__ import annotations

from pathlib import Path

import pytest

from securepad import settings as s
from securepad.clipboard import ClipboardGuard
from securepad.idle import IdleTimer


class FakeBackend:
    def __init__(self) -> None:
        self.content: str | None = None
        self.seq = 0

    def set_text(self, text: str) -> int:
        self.content = text
        self.seq += 1
        return self.seq

    def is_ours(self, token: int) -> bool:
        return token == self.seq

    def clear(self) -> None:
        self.content = None

    def other_app_copies(self, text: str) -> None:
        self.content = text
        self.seq += 1


class FakeScheduler:
    def __init__(self) -> None:
        self.jobs: list[tuple[int, object]] = []

    def __call__(self, ms: int, fn: object) -> None:
        self.jobs.append((ms, fn))

    def run_all(self) -> None:
        jobs, self.jobs = self.jobs, []
        for _ms, fn in jobs:
            fn()  # type: ignore[operator]


def test_guard_clears_after_timeout() -> None:
    backend, sched = FakeBackend(), FakeScheduler()
    guard = ClipboardGuard(backend, sched, 30)
    guard.copy("pw=Secr3t!")
    assert backend.content == "pw=Secr3t!"
    assert sched.jobs[0][0] == 30_000
    sched.run_all()
    assert backend.content is None


def test_guard_keeps_other_apps_content() -> None:
    backend, sched = FakeBackend(), FakeScheduler()
    guard = ClipboardGuard(backend, sched, 30)
    guard.copy("secret")
    backend.other_app_copies("from excel")
    sched.run_all()
    assert backend.content == "from excel"


def test_guard_second_copy_restarts_timer() -> None:
    backend, sched = FakeBackend(), FakeScheduler()
    guard = ClipboardGuard(backend, sched, 30)
    guard.copy("first")
    first_job = sched.jobs.pop(0)
    guard.copy("second")
    first_job[1]()  # 이전 타이머 만료: 새 복사본을 지우면 안 됨
    assert backend.content == "second"
    sched.run_all()
    assert backend.content is None


def test_guard_clear_now() -> None:
    backend, sched = FakeBackend(), FakeScheduler()
    guard = ClipboardGuard(backend, sched, 30)
    guard.clear_now()  # 복사한 적 없음: 아무것도 안 함
    guard.copy("secret")
    guard.clear_now()
    assert backend.content is None


def test_idle_timer() -> None:
    now = [100.0]
    timer = IdleTimer(600, clock=lambda: now[0])
    now[0] += 599
    assert not timer.expired()
    timer.touch()
    now[0] += 599
    assert not timer.expired()
    now[0] += 1
    assert timer.expired()


def test_settings_default_and_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    assert s.load(path) == s.Settings(10, 30)
    s.save(path, s.Settings(5, 15))
    assert s.load(path) == s.Settings(5, 15)


def test_settings_invalid_falls_back(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text('{"lock_minutes": -1, "clipboard_seconds": 30}', encoding="utf-8")
    assert s.load(path) == s.Settings()
    path.write_text("not json", encoding="utf-8")
    assert s.load(path) == s.Settings()


@pytest.mark.parametrize(("lock", "clip"), [(0, 30), (121, 30), (10, 4), (10, 601)])
def test_settings_out_of_range_rejected(tmp_path: Path, lock: int, clip: int) -> None:
    with pytest.raises(ValueError, match="사이"):
        s.save(tmp_path / "settings.json", s.Settings(lock, clip))

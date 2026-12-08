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


# ---- 찾기 (이모지 포함 본문) ------------------------------------------------
from securepad.instance_lock import AlreadyRunning, InstanceLock
from securepad.ui import textsearch


@pytest.mark.parametrize("surrogates", [True, False])
def test_col_conversion_round_trip(surrogates: bool) -> None:
    line = "a😀b한c🔐"
    for i in range(len(line) + 1):
        assert textsearch.py_index(line, textsearch.tk_col(line, i, surrogates), surrogates) == i
    assert textsearch.tk_col(line, 2, True) == 3
    assert textsearch.tk_col(line, 2, False) == 2


def test_find_case_insensitive_and_wraps() -> None:
    lines = ["host=A😀", "USER=admin", "user=root"]
    assert textsearch.find(lines, 0, 0, "user") == (1, 0, 4)
    assert textsearch.find(lines, 1, 1, "user") == (2, 0, 4)
    assert textsearch.find(lines, 2, 1, "user") == (1, 0, 4)  # 처음부터 다시
    assert textsearch.find(lines, 0, 0, "😀") == (0, 6, 7)
    assert textsearch.find(lines, 0, 0, "zzz") is None
    assert textsearch.find(lines, 0, 0, "") is None
    assert textsearch.find(lines, 0, 0, "a.b") is None  # 정규식 문자로 해석하지 않음


# ---- 단일 인스턴스 -------------------------------------------------------------
def test_instance_lock_blocks_second(tmp_path: Path) -> None:
    first = InstanceLock(tmp_path / "vault")
    first.acquire()
    second = InstanceLock(tmp_path / "vault")
    with pytest.raises(AlreadyRunning):
        second.acquire()
    first.release()
    second.acquire()
    second.release()


def test_guard_retries_when_clipboard_busy() -> None:
    backend, sched = FakeBackend(), FakeScheduler()
    busy = {"left": 2}
    real_clear = backend.clear

    def flaky_clear() -> None:
        if busy["left"]:
            busy["left"] -= 1
            raise OSError("클립보드를 열 수 없습니다")
        real_clear()

    backend.clear = flaky_clear  # type: ignore[method-assign]
    guard = ClipboardGuard(backend, sched, 30)
    guard.copy("secret")
    sched.run_all()  # 1차 실패 -> 재시도 예약
    assert backend.content == "secret"
    assert sched.jobs and sched.jobs[0][0] == 1000
    sched.run_all()  # 2차 실패
    sched.run_all()  # 3차 성공
    assert backend.content is None


def test_guard_notifies_after_giving_up() -> None:
    backend, sched = FakeBackend(), FakeScheduler()
    failures = []

    def always_busy() -> None:
        raise OSError("busy")

    backend.clear = always_busy  # type: ignore[method-assign]
    guard = ClipboardGuard(backend, sched, 30, on_fail=lambda: failures.append(1))
    guard.copy("secret")
    for _ in range(62):
        sched.run_all()
    assert failures == [1]
    assert sched.jobs == []


def test_guard_clear_or_retry_schedules_retry() -> None:
    backend, sched = FakeBackend(), FakeScheduler()
    busy = {"left": 1}
    real_clear = backend.clear

    def flaky() -> None:
        if busy["left"]:
            busy["left"] -= 1
            raise OSError("busy")
        real_clear()

    backend.clear = flaky  # type: ignore[method-assign]
    guard = ClipboardGuard(backend, sched, 30)
    guard.copy("secret")
    sched.jobs.clear()  # 30초 타이머는 무시
    guard.clear_or_retry()
    assert backend.content == "secret"
    sched.run_all()
    assert backend.content is None

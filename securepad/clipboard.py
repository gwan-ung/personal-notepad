"""클립보드 보호: 복사한 내용을 일정 시간 뒤 지우고, Windows 클립보드 기록에 남기지 않는다."""
from __future__ import annotations

import sys
import tkinter
from collections.abc import Callable
from typing import Any, Protocol


class ClipboardBackend(Protocol):
    def set_text(self, text: str) -> Any:
        """텍스트를 넣고, 나중에 '아직 우리 내용인지' 확인할 토큰을 돌려준다."""

    def is_ours(self, token: Any) -> bool: ...

    def clear(self) -> None: ...


class TkClipboard:
    """Windows 외 환경용. 내용 비교로 소유 여부를 판단한다."""

    def __init__(self, widget: Any) -> None:
        self._widget = widget

    def set_text(self, text: str) -> Any:
        self._widget.clipboard_clear()
        self._widget.clipboard_append(text)
        self._widget.update_idletasks()
        return text

    def is_ours(self, token: Any) -> bool:
        try:
            return self._widget.clipboard_get() == token
        except tkinter.TclError:  # 클립보드가 비었거나 텍스트가 아님
            return False

    def clear(self) -> None:
        self._widget.clipboard_clear()
        self._widget.update_idletasks()


class WindowsClipboard:
    """Win32 API로 직접 넣는다. 클립보드 기록(Win+V)·클라우드 동기화 제외 표시를 함께 단다."""

    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002

    def __init__(self, hwnd: int | None = None) -> None:
        import ctypes
        from ctypes import wintypes

        self._ctypes = ctypes
        u = ctypes.WinDLL("user32", use_last_error=True)
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        u.OpenClipboard.argtypes = [wintypes.HWND]
        u.OpenClipboard.restype = wintypes.BOOL
        u.CloseClipboard.restype = wintypes.BOOL
        u.EmptyClipboard.restype = wintypes.BOOL
        u.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
        u.SetClipboardData.restype = wintypes.HANDLE
        u.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
        u.RegisterClipboardFormatW.restype = wintypes.UINT
        u.GetClipboardSequenceNumber.restype = wintypes.DWORD
        k.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        k.GlobalAlloc.restype = wintypes.HGLOBAL
        k.GlobalLock.argtypes = [wintypes.HGLOBAL]
        k.GlobalLock.restype = wintypes.LPVOID
        k.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
        k.GlobalUnlock.restype = wintypes.BOOL
        k.GlobalFree.argtypes = [wintypes.HGLOBAL]
        k.GlobalFree.restype = wintypes.HGLOBAL
        self._u, self._k = u, k
        self._hwnd = hwnd
        self._fmt_exclude = u.RegisterClipboardFormatW("ExcludeClipboardContentFromMonitorProcessing")
        self._fmt_history = u.RegisterClipboardFormatW("CanIncludeInClipboardHistory")
        self._fmt_cloud = u.RegisterClipboardFormatW("CanUploadToCloudClipboard")

    def _open(self) -> None:
        import time

        for _ in range(10):
            if self._u.OpenClipboard(self._hwnd):
                return
            time.sleep(0.02)
        raise OSError("클립보드를 열 수 없습니다")

    def _alloc(self, data: bytes) -> int:
        handle = self._k.GlobalAlloc(self.GMEM_MOVEABLE, max(len(data), 1))
        if not handle:
            raise OSError("메모리 할당 실패")
        pointer = self._k.GlobalLock(handle)
        if not pointer:
            self._k.GlobalFree(handle)
            raise OSError("메모리 잠금 실패")
        self._ctypes.memmove(pointer, data, len(data))
        self._k.GlobalUnlock(handle)
        return handle

    def set_text(self, text: str) -> Any:
        zero_dword = (0).to_bytes(4, "little")
        payloads = [
            # 기록·동기화 제외 표시를 먼저 넣어, 텍스트가 들어가는 순간부터 표시가 붙어 있게 한다
            (self._fmt_exclude, zero_dword),
            (self._fmt_history, zero_dword),
            (self._fmt_cloud, zero_dword),
            (self.CF_UNICODETEXT, (text + "\0").encode("utf-16-le", errors="surrogatepass")),
        ]
        self._open()
        try:
            self._u.EmptyClipboard()
            for fmt, data in payloads:
                handle = self._alloc(data)
                if not self._u.SetClipboardData(fmt, handle):
                    self._k.GlobalFree(handle)
                    self._u.EmptyClipboard()  # 일부만 들어간 상태를 남기지 않는다
                    raise OSError("클립보드 쓰기 실패")
        finally:
            self._u.CloseClipboard()
        return self._u.GetClipboardSequenceNumber()

    def is_ours(self, token: Any) -> bool:
        return self._u.GetClipboardSequenceNumber() == token

    def clear(self) -> None:
        self._open()
        try:
            self._u.EmptyClipboard()
        finally:
            self._u.CloseClipboard()


def default_backend(widget: Any) -> ClipboardBackend:
    if sys.platform == "win32":
        widget.update_idletasks()
        return WindowsClipboard(hwnd=int(widget.wm_frame(), 16))
    return TkClipboard(widget)


class ClipboardGuard:
    """복사 후 seconds초가 지나면, 그 사이 다른 내용으로 바뀌지 않았을 때만 지운다."""

    def __init__(
        self,
        backend: ClipboardBackend,
        schedule: Callable[[int, Callable[[], None]], Any],
        seconds: int,
        on_fail: Callable[[], None] | None = None,
    ) -> None:
        self._backend = backend
        self._on_fail = on_fail
        self._schedule = schedule
        self.seconds = seconds
        self._token: Any = None
        self._generation = 0

    def copy(self, text: str) -> None:
        self._token = self._backend.set_text(text)
        self._generation += 1
        generation = self._generation
        self._schedule(self.seconds * 1000, lambda: self._expire(generation))

    def _expire(self, generation: int, attempt: int = 0) -> None:
        if generation != self._generation:
            return
        try:
            self.clear_now()
        except OSError:
            # 다른 프로그램이 클립보드를 잡고 있음: 1초 뒤 다시 시도 (최대 1분)
            if attempt < 60:
                self._schedule(1000, lambda: self._expire(generation, attempt + 1))
            elif self._on_fail is not None:
                self._on_fail()

    def clear_or_retry(self) -> None:
        """잠금 시 호출. 지금 못 지우면 1초 간격 재시도를 예약한다."""
        try:
            self.clear_now()
        except OSError:
            self._generation += 1
            generation = self._generation
            self._schedule(1000, lambda: self._expire(generation, 1))

    def clear_now(self) -> None:
        """잠금·종료 시 호출. 우리가 넣은 내용이 그대로일 때만 지운다."""
        if self._token is not None and self._backend.is_ours(self._token):
            self._backend.clear()
        self._token = None

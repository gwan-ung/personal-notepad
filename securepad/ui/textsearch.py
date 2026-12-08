"""Tk Text 위젯용 찾기. Tk의 -nocase 검색은 이모지가 있는 본문에서 강제 종료되므로 Python에서 찾는다."""
from __future__ import annotations

import re


def _units(ch: str, surrogates: bool) -> int:
    return 2 if surrogates and ord(ch) > 0xFFFF else 1


def tk_col(line: str, index: int, surrogates: bool) -> int:
    """Python 문자열 위치 -> Tk 열 번호."""
    return sum(_units(ch, surrogates) for ch in line[:index])


def py_index(line: str, col: int, surrogates: bool) -> int:
    """Tk 열 번호 -> Python 문자열 위치 (서로게이트 중간이면 다음 문자로)."""
    units = 0
    for i, ch in enumerate(line):
        if units >= col:
            return i
        units += _units(ch, surrogates)
    return len(line)


def find(lines: list[str], line_no: int, start: int, query: str) -> tuple[int, int, int] | None:
    """(line_no, start) 이후 처음 나오는 query를 대소문자 무시로 찾고, 없으면 처음부터 다시 찾는다.

    line_no는 0부터. 돌려주는 값은 (줄 번호, 시작 위치, 끝 위치) — Python 문자열 기준.
    """
    if not query or not lines:
        return None
    pattern = re.compile(re.escape(query), re.IGNORECASE)
    for current in range(line_no, len(lines)):
        match = pattern.search(lines[current], start if current == line_no else 0)
        if match:
            return current, match.start(), match.end()
    for current in range(line_no + 1):  # 처음부터 다시
        match = pattern.search(lines[current])
        if match:
            return current, match.start(), match.end()
    return None

"""보안 노트패드 실행 파일. Windows에서는 `pythonw notepad.pyw`로 실행한다."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))


def main() -> None:
    parser = argparse.ArgumentParser(description="개인용 보안 노트패드")
    parser.add_argument("--vault", type=Path, default=BASE_DIR / "vault", help="볼트 폴더 (기본: 프로그램 옆 vault)")
    args = parser.parse_args()

    try:
        import cryptography  # noqa: F401
    except ImportError:
        import tkinter as tk
        from tkinter import messagebox

        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(
            "보안 노트패드",
            "cryptography 패키지가 없습니다.\n명령 프롬프트에서 'python -m pip install cryptography'를 실행하세요.\n자세한 방법은 README를 참고하세요.",
        )
        return

    from securepad.ui.app import run

    run(args.vault.resolve(), BASE_DIR / "settings.json")


if __name__ == "__main__":
    main()

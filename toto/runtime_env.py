"""長時間起動中の親プロセスでも、Windows保存済み環境変数を安全に読む。"""

from __future__ import annotations

import os


def get_runtime_value(name: str) -> str:
    """環境変数を取得する。値はログへ出さず、存在しない場合だけ空文字を返す。"""

    value = os.environ.get(name, "").strip()
    if value or os.name != "nt":
        return value

    # Codexなどが環境変数設定前から起動している場合に、現在ユーザーの保存値を補完する。
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as registry_key:
            stored, _ = winreg.QueryValueEx(registry_key, name)
        return str(stored).strip()
    except (FileNotFoundError, OSError, TypeError):
        return ""


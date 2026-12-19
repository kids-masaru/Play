"""GPU のない環境でも既存の定時処理を動かすための共通設定。"""

import os


def local_llm_enabled() -> bool:
    """明示的に off にした場合だけローカル推論を停止する。"""
    return os.environ.get("BOAT_LOCAL_LLM", "on").strip().lower() != "off"

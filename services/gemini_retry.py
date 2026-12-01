"""Gemini 連線逾時設定、暫時性錯誤（503 忙碌、429 額度、500/504、逾時）的短暫重試、斷線判斷與中文提示。

給 rag_service（問答）、llm_service（AI 分析）與 c_retriever（嵌入）共用：線上互動只多等幾秒，
仍失敗時回傳使用者看得懂的中文訊息，原始錯誤另存於 error_message 供除錯。
外部套件：google-genai（建立 Client 時才載入）。
"""

from __future__ import annotations

import errno
import re
import socket
import time
from typing import Any, Callable

TRANSIENT_CODES = (429, 500, 503, 504)
# 沒有錯誤碼屬性時才看訊息：狀態碼須緊接大寫狀態名稱（如「503 UNAVAILABLE」）或前面標明
# HTTP／code／status，避免把「limit is 1500」「500 tokens」等一般數字誤判為暫時性錯誤。
_TRANSIENT_PATTERN = re.compile(
    r"\b(?:429|500|503|504)\s+[A-Z][A-Z_]{3,}"
    r"|\b(?:HTTP|code|status)\W{0,4}(?:429|500|503|504)\b"
    r"|\b(?:RESOURCE_EXHAUSTED|UNAVAILABLE|DEADLINE_EXCEEDED)\b"
    r"|high demand|overloaded",
)
# HTTP 函式庫（httpx／httpcore／requests 等）的連線類例外名稱；不含 LocalProtocolError、ProxyError，
# 這兩類可能來自金鑰格式錯誤或代理回傳的 4xx。
_NETWORK_CLASS_NAMES = frozenset({
    "ConnectError", "ConnectTimeout", "ConnectionError", "NetworkError", "RemoteProtocolError",
})
_NETWORK_ERRNOS = frozenset({errno.ENETDOWN, errno.ENETUNREACH, errno.EHOSTUNREACH})
ONLINE_DELAYS = (1.5, 3.0)   # 線上互動：最多再試 2 次，總等待約 4.5 秒
RETRY_BUDGET = 20.0          # 已耗時超過此秒數就不再重試，避免逾時乘上重試次數

# 各用途的連線逾時（秒）；Gemini API 不接受低於 10 秒的期限。
RAG_TIMEOUT = 30.0
ANALYSIS_TIMEOUT = 90.0      # AI 分析送出的資料較多
EMBED_QUERY_TIMEOUT = 15.0   # 問題嵌入失敗會改用關鍵字，不需久等
EMBED_DOCUMENT_TIMEOUT = 60.0

BUSY_MESSAGE = "Gemini 服務目前忙碌、回應逾時或已達使用上限，暫時無法產生回答。請稍候幾秒再問一次。"
NETWORK_MESSAGE = "無法連線到 Gemini 服務，請檢查網路連線（或代理、防火牆設定）後再試一次。"


def make_client(api_key: str, timeout: float) -> Any:
    """建立帶有逾時的 Gemini Client；timeout 單位為秒（SDK 使用毫秒）。"""
    from google import genai
    from google.genai import types

    return genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=int(timeout * 1000)))


def is_timeout(err: BaseException) -> bool:
    """內建 TimeoutError 或 HTTP 函式庫的逾時例外；依類別名稱判斷，不綁定 httpx 版本。"""
    return isinstance(err, TimeoutError) or any(
        cls.__name__ in ("TimeoutException", "Timeout") for cls in type(err).__mro__)


def is_transient(err: BaseException) -> bool:
    """依錯誤碼、逾時或訊息判斷是否為暫時性錯誤；有錯誤碼時以錯誤碼為準，金鑰錯誤、格式錯誤等不重試。"""
    seen: set[int] = set()
    while err is not None and id(err) not in seen:
        seen.add(id(err))
        code = getattr(err, "code", None) or getattr(err, "status_code", None)
        if isinstance(code, int):
            return code in TRANSIENT_CODES
        if is_timeout(err) or _TRANSIENT_PATTERN.search(str(err)):
            return True
        err = err.__cause__
    return False


def is_network_error(err: BaseException) -> bool:
    """判斷是否連不到主機（斷線、DNS 失敗、連線被拒或中斷）；依例外類別判斷並追 __cause__。

    有錯誤碼代表伺服器已回應（如 4xx 金鑰錯誤），不算斷線。除連線逾時外，斷線不列入 is_transient、
    不重試：數秒內通常不會恢復，直接改用快取或關鍵字檢索較快。
    """
    seen: set[int] = set()
    while err is not None and id(err) not in seen:
        seen.add(id(err))
        code = getattr(err, "code", None) or getattr(err, "status_code", None)
        if isinstance(code, int):
            return False
        if isinstance(err, (ConnectionError, socket.gaierror)):
            return True
        if isinstance(err, OSError) and err.errno in _NETWORK_ERRNOS:
            return True
        if any(cls.__name__ in _NETWORK_CLASS_NAMES for cls in type(err).__mro__):
            return True
        err = err.__cause__
    return False


def with_retry(call: Callable[[], Any], *, delays: tuple[float, ...] = ONLINE_DELAYS,
               sleep: Callable[[float], None] = time.sleep) -> Any:
    """執行 call；暫時性錯誤時依 delays 等待後重試，其餘錯誤或已超過 RETRY_BUDGET 時立即拋出。"""
    started = time.monotonic()
    for delay in (*delays, None):
        try:
            return call()
        except Exception as err:
            if (delay is None or not is_transient(err)
                    or time.monotonic() - started >= RETRY_BUDGET):
                raise
            sleep(delay)
    raise AssertionError("unreachable")


def friendly_message(err: BaseException, prefix: str) -> str:
    """斷線與暫時性錯誤回中文提示；其他錯誤保留原訊息（多為設定問題，需要看到細節）。"""
    if is_network_error(err):
        return NETWORK_MESSAGE
    return BUSY_MESSAGE if is_transient(err) else f"{prefix}{err}"

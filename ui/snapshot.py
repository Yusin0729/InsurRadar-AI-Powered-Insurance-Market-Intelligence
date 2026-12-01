"""快照載入快取：以檔案路徑、修改時間與大小為鍵，避免每次 rerun 重新讀檔與驗證；外部套件：streamlit。

- 快取值由 st.cache_data 序列化保存，每次取得的都是獨立副本，不同 session 不會互相污染。
- 載入或驗證失敗時例外直接拋出，st.cache_data 不會保存錯誤結果，也不會退回其他快照。
"""

from pathlib import Path
import warnings

import streamlit as st

from services import data_service
from services.data_service import DatasetWarning, load_schema
from services.report_service import snapshot_digest
from services.validation import validate_dataset

_LOADED_KEY = "_loaded_snapshot"


def _file_key(path):
    """（解析後路徑, mtime_ns, 大小）；檔案無法讀取時回傳 None，由載入服務回報錯誤。"""
    try:
        resolved = Path(path).resolve()
        stat = resolved.stat()
    except OSError:
        return None
    return str(resolved), stat.st_mtime_ns, stat.st_size


def read_snapshot(path, loader):
    """呼叫載入服務並收集 DatasetWarning；不經快取。"""
    with warnings.catch_warnings(record=True) as captured:
        warnings.simplefilter("always", DatasetWarning)
        dataset = loader(path)
    return dataset, [str(item.message) for item in captured if issubclass(item.category, DatasetWarning)]


@st.cache_data(show_spinner=False, max_entries=4)
def _read_cached(file_key, schema_key):
    dataset, notices = read_snapshot(file_key[0], data_service.load_dataset)
    return dataset, notices, snapshot_digest(dataset)


@st.cache_data(show_spinner=False, max_entries=4)
def _report_cached(digest, schema_key, _dataset):
    return validate_dataset(_dataset, load_schema())


def load_snapshot(path, loader):
    """載入快照並記住內容雜湊；loader 若不是正式載入服務（例如測試替身）則不快取。"""
    st.session_state.pop(_LOADED_KEY, None)
    target = Path(path) if path else data_service.DEFAULT_DATASET_PATH
    if not target.is_absolute():
        target = data_service.PROJECT_ROOT / target
    keys = _file_key(target), _file_key(data_service.SCHEMA_PATH)
    if loader is not data_service.load_dataset or None in keys:
        return read_snapshot(path, loader)
    dataset, notices, digest = _read_cached(*keys)
    st.session_state[_LOADED_KEY] = (dataset, digest)
    return dataset, notices


def cached_digest(dataset):
    """目前這次執行由快取載入的同一個快照物件才回傳雜湊；其他物件回傳 None，由呼叫端即時計算。"""
    loaded = st.session_state.get(_LOADED_KEY)
    return loaded[1] if loaded and loaded[0] is dataset else None


def snapshot_report(dataset):
    """證據視窗用的完整驗證報告；同一快照內容與 schema 只驗證一次。"""
    digest, schema_key = cached_digest(dataset), _file_key(data_service.SCHEMA_PATH)
    if digest is None or schema_key is None:
        return validate_dataset(dataset, load_schema())
    return _report_cached(digest, schema_key, dataset)

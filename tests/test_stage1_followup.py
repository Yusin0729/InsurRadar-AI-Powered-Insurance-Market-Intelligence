"""階段 1 補強測試：斷線提示與快取退回、檢索狀態的執行緒隔離、共用斷詞與依賴宣告；不連線。

執行：python -B -m unittest discover -s tests -p test_stage1_followup.py -v
外部套件：httpx（google-genai 附帶）、google-genai（只建立例外物件）。
"""

import errno
import inspect
from pathlib import Path
import re
import socket
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from google import genai

from services import c_rerank, gemini_retry as gr, retriever as retriever_module
from services.c_integration import get_retriever, reset_retrievers
from services.c_retriever import HybridRetriever, describe_mode
from services.data_service import load_dataset
from services.demo_cache import answer_with_demo_cache, make_entry, save_entries
from services.llm_service import LLMAPIError, call_gemini_api
from services.rag_service import answer_rag_query

ROOT = Path(__file__).resolve().parents[1]
OFFLINE = httpx.ConnectError("[Errno 11001] getaddrinfo failed")


def wrap(cause, text="Gemini API 呼叫過程中發生錯誤"):
    try:
        raise RuntimeError(text) from cause
    except RuntimeError as err:
        return err


def failing_client(err):
    calls = []

    def generate_content(**kwargs):
        calls.append(1)
        raise err
    return SimpleNamespace(models=SimpleNamespace(generate_content=generate_content)), calls


class NetworkErrorTest(unittest.TestCase):
    def test_connection_failures_are_network_errors(self):
        # 模擬 requests：與內建同名，但不是內建 ConnectionError 的子類別
        requests_error = type("ConnectionError", (OSError,), {})
        for err in (OFFLINE, httpx.ReadError("x"), httpx.RemoteProtocolError("disconnected"),
                    httpx.ConnectTimeout("x"), ConnectionRefusedError(), ConnectionResetError(),
                    socket.gaierror(11001, "getaddrinfo failed"), OSError(errno.ENETUNREACH, "unreachable"),
                    requests_error("Max retries exceeded")):
            with self.subTest(err=repr(err)):
                self.assertTrue(gr.is_network_error(err))
                self.assertTrue(gr.is_network_error(wrap(wrap(err))))
                self.assertEqual(gr.friendly_message(wrap(err), "失敗："), gr.NETWORK_MESSAGE)

    def test_server_responses_and_local_errors_are_not_network_errors(self):
        def api_error(cls, code):
            return cls(code, {"error": {"code": code, "status": "X", "message": "connection failed"}})
        coded = api_error(genai.errors.ClientError, 400)
        coded.__cause__ = OFFLINE  # 已有錯誤碼時以錯誤碼為準
        for err in (api_error(genai.errors.ClientError, 400), api_error(genai.errors.ClientError, 403),
                    api_error(genai.errors.ServerError, 503), coded, ValueError("API key not valid"),
                    ValueError("ConnectError getaddrinfo failed"), httpx.LocalProtocolError("Illegal header value"),
                    httpx.ProxyError("407 Proxy Authentication Required"), httpx.ReadTimeout("x"),
                    FileNotFoundError(2, "x")):
            with self.subTest(err=repr(err)):
                self.assertFalse(gr.is_network_error(err))
                self.assertFalse(gr.is_network_error(wrap(err)))
        self.assertEqual(gr.friendly_message(httpx.ReadTimeout("x"), "失敗："), gr.BUSY_MESSAGE)

    def test_llm_message_is_friendly_without_retry(self):
        client, calls = failing_client(OFFLINE)
        with patch("services.gemini_retry.time.sleep") as sleep, self.assertRaises(LLMAPIError) as caught:
            call_gemini_api("p", api_key="k", client=client)
        self.assertEqual(str(caught.exception), gr.NETWORK_MESSAGE)
        self.assertEqual(len(calls), 1)
        sleep.assert_not_called()

    def test_llm_keeps_other_messages(self):
        for err, text in ((httpx.ReadTimeout("x"), gr.BUSY_MESSAGE),
                          (ValueError("API key not valid"), "Gemini API 呼叫過程中發生錯誤：API key not valid")):
            client, _ = failing_client(err)
            with patch("services.gemini_retry.time.sleep"), self.assertRaises(LLMAPIError) as caught:
                call_gemini_api("p", api_key="k", client=client)
            self.assertEqual(str(caught.exception), text)


class OfflineCacheTest(unittest.TestCase):
    def setUp(self):
        self.dataset = load_dataset()
        evidence = self.dataset["evidence"][0]
        self.question = "測試斷線題目的宣告利率？"
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "cache.json"
        self.hit = {"evidence_id": evidence["evidence_id"], "excerpt": evidence["excerpt"], "score": 0.9,
                    "source_title": evidence["source_title"], "source_type": evidence["source_type"]}
        cached = {"status": "success", "query": self.question, "answer": "依據原文回答。",
                  "citations": [evidence["evidence_id"]], "retrieved_evidence": [self.hit],
                  "verification_passed": True, "is_mock": True, "created_at": "2026-11-05T10:00:00+00:00"}
        entry = make_entry(cached, dataset_id=self.dataset["dataset_id"], model="fake")
        save_entries([entry], self.path)

    def ask(self, err, question=None):
        client, _ = failing_client(err)
        retriever = SimpleNamespace(search=lambda query, top_k=3: [dict(self.hit)])

        def answer_fn(query, dataset, *, retriever=None):
            return answer_rag_query(query, dataset, retriever=retriever, api_key="k", client=client)
        return answer_with_demo_cache(question or self.question, self.dataset, retriever=retriever,
                                      answer_fn=answer_fn, path=self.path, forced=False)

    def test_offline_falls_back_to_cache(self):
        result = self.ask(OFFLINE)
        self.assertTrue(result.get("from_cache"))
        self.assertEqual(result["cache_reason"], "fallback")

    def test_offline_without_cache_shows_friendly_message(self):
        result = self.ask(OFFLINE, "沒有快取的題目")
        self.assertEqual((result["status"], result["answer"]), ("error", gr.NETWORK_MESSAGE))
        self.assertIn("getaddrinfo", result["error_message"])  # 原始錯誤保留供除錯

    def test_key_error_does_not_use_cache(self):
        err = genai.errors.ClientError(400, {"error": {"code": 400, "status": "INVALID_ARGUMENT",
                                                       "message": "API key not valid"}})
        result = self.ask(err)
        self.assertFalse(result.get("from_cache"))
        self.assertIn("API key not valid", result["answer"])


def embed_rows(texts):
    return [[1.0, float(len(text) % 5)] for text in texts]


def run_thread(target):
    """於新執行緒執行並回傳結果；執行緒內的例外會重新拋出。"""
    box = {}

    def runner():
        try:
            box["value"] = target()
        except BaseException as err:
            box["error"] = err
    thread = threading.Thread(target=runner, daemon=True)
    thread.start()
    thread.join(10)
    if "error" in box:
        raise box["error"]
    return box["value"]


class SharedRetrieverTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dataset = load_dataset()

    def make(self, embedder):
        return HybridRetriever(self.dataset, embedder=embedder, index_dir=None, min_score=0.0)

    def test_search_state_is_not_overwritten_by_other_session(self):
        def embedder(texts, task_type):
            if task_type == "RETRIEVAL_QUERY" and "失敗" in texts[0]:
                raise RuntimeError("嵌入錯誤")
            return embed_rows(texts)
        shared = self.make(embedder)
        shared.search("宣告利率")

        def other_session():
            shared.search("失敗的宣告利率")
            return shared.last_mode, shared.last_error
        mode, error = run_thread(other_session)
        self.assertEqual(mode, "keyword")
        self.assertIn("嵌入錯誤", error)
        self.assertEqual((shared.last_mode, shared.last_error), ("hybrid", None))
        self.assertIn("混合", describe_mode(shared))

        shared.search("失敗的宣告利率")
        run_thread(lambda: shared.search("宣告利率"))
        self.assertEqual(shared.last_mode, "keyword")
        self.assertIn("嵌入錯誤", shared.last_error)
        self.assertEqual(run_thread(lambda: (shared.last_mode, shared.last_error)), ("keyword", None))

    def test_index_failure_reason_is_visible_to_every_session(self):
        def embedder(texts, task_type):
            raise RuntimeError("建立錯誤")
        shared = self.make(embedder)
        shared.search("宣告利率")

        def other_session():  # 冷卻中，未自行呼叫嵌入
            shared.search("宣告利率")
            return shared.last_error
        self.assertIn("建立錯誤", run_thread(other_session))

    def test_empty_query_resets_previous_result(self):
        shared = self.make(lambda texts, task_type: embed_rows(texts))
        shared.search("宣告利率")
        self.assertEqual(shared.search(" "), [])
        self.assertEqual(shared.last_mode, "keyword")

    def test_other_searches_use_keyword_while_index_is_building(self):
        entered, release, builds = threading.Event(), threading.Event(), []

        def embedder(texts, task_type):
            if task_type == "RETRIEVAL_DOCUMENT":
                builds.append(1)
                entered.set()
                release.wait(5)
            return embed_rows(texts)
        shared = self.make(embedder)
        modes = []

        def builder():
            shared.search("宣告利率")
            modes.append(shared.last_mode)
        thread = threading.Thread(target=builder, daemon=True)
        thread.start()
        self.assertTrue(entered.wait(5))
        try:
            for _ in range(3):
                self.assertTrue(run_thread(lambda: shared.search("宣告利率")))
        finally:
            release.set()
            thread.join(10)
        self.assertEqual((len(builds), modes), (1, ["hybrid"]))

    def test_index_is_claimed_atomically(self):
        """多個執行緒同時進入冷卻檢查時，仍只能有一個開始建立。"""
        count, builds = 4, []
        barrier = threading.Barrier(count)

        def embedder(texts, task_type):
            if task_type == "RETRIEVAL_DOCUMENT":
                builds.append(1)
            return embed_rows(texts)
        shared = self.make(embedder)

        class SlowCooldown(float):
            """比較時暫停，讓「檢查」與「佔用」之間出現空隙以放大競爭。"""

            def __gt__(self, other):
                time.sleep(0.05)
                return False
        shared._next_index_try = SlowCooldown()

        def ensure():
            barrier.wait(5)
            shared._ensure_index()
        threads = [threading.Thread(target=ensure, daemon=True) for _ in range(count)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        self.assertEqual(len(builds), 1)

    def test_interrupted_build_can_be_retried(self):
        state = {"stop": True}

        def embedder(texts, task_type):
            if state["stop"]:
                raise KeyboardInterrupt
            return embed_rows(texts)
        shared = self.make(embedder)
        with self.assertRaises(KeyboardInterrupt):
            shared.search("宣告利率")
        state["stop"] = False
        shared.search("宣告利率")
        self.assertEqual(shared.last_mode, "hybrid")

    def test_get_retriever_is_shared_between_threads(self):
        self.addCleanup(reset_retrievers)
        reset_retrievers()
        with patch("services.c_retriever.default_embedder", return_value=None):
            first = get_retriever(self.dataset)
            self.assertIs(run_thread(lambda: get_retriever(self.dataset)), first)


class SharedTokenizerTest(unittest.TestCase):
    def test_public_tokenizer_keeps_behaviour(self):
        extract = retriever_module.extract_query_tokens
        self.assertEqual(extract(" 宣告利率 3.1% "), {"宣告利率", "3.1%", "宣告", "告利", "利率", "宣告利", "告利率"})
        self.assertEqual(extract("ACUPL 的"), {"acupl"})
        self.assertEqual((extract("的"), extract("險"), extract("")), (set(), {"險"}, set()))

    def test_mock_and_reranker_share_the_function(self):
        dataset = load_dataset()
        with patch("services.retriever.extract_query_tokens", return_value=set()) as mock_tokens:
            self.assertEqual(retriever_module.MockRetriever(dataset).search("宣告利率"), [])
        mock_tokens.assert_called_once()
        evidence = {item["evidence_id"]: item for item in dataset["evidence"] if item.get("excerpt")}
        reranker = c_rerank.Reranker(dataset, evidence)
        with patch("services.c_rerank.extract_query_tokens", return_value=set()) as rerank_tokens:
            self.assertEqual(reranker.keyword_scores(reranker.profile("宣告利率")), {})
        rerank_tokens.assert_called_once()
        self.assertNotIn("MockRetriever(", inspect.getsource(c_rerank))


class ProjectFilesTest(unittest.TestCase):
    def test_pydantic_is_declared_and_placeholder_removed(self):
        text = (ROOT / "requirements.txt").read_text(encoding="utf-8")
        self.assertRegex(text, re.compile(r"^pydantic\b", re.MULTILINE))
        self.assertFalse((ROOT / "ui" / "placeholders.py").exists())


if __name__ == "__main__":
    unittest.main()

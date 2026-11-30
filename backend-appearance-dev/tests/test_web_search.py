import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from src.open_llm_vtuber.agent.transformers import tts_filter
from src.open_llm_vtuber.config_manager import TTSPreprocessorConfig
from src.open_llm_vtuber.mcpp.tool_executor import ToolExecutor
from src.open_llm_vtuber.mcpp.tool_manager import ToolManager
from src.open_llm_vtuber.mcpp.types import FormattedTool
from src.open_llm_vtuber.mcpp.web_search import SEARCH_ALIAS, classify_web, execute_search, format_claims, model_evidence, parse_search


def hit(url="https://docs.python.org/3/library/asyncio.html", **changes):
    return {"title": "Python asyncio", "url": url, "snippet": "Library reference", **changes}


def manager():
    schema = {"properties": {"query": {"type": "string"}, "max_results": {"type": "integer"}}, "required": ["query"]}
    return ToolManager([{"function": {"name": SEARCH_ALIAS}}],
                       initial_tools_dict={SEARCH_ALIAS: FormattedTool(schema, "mio_web", tool_name="search")})


class WebPolicyTests(unittest.TestCase):
    def test_explicit_current_and_local_intents(self):
        for text in ("인터넷에서 Python asyncio 공식 문서를 찾아줘.", "최근 게임 업데이트를 알려줘.",
                     "공식 개발 문서를 찾아줘.", "최근 출시된 게임을 조사해 줘.", "최신 AI 소식을 알려줘."):
            with self.subTest(text=text):
                self.assertTrue(classify_web(text).query)
        for text in ("안녕", "오늘 뭐 했어?", "웃어 봐", "현재 서울 시각을 알려줘", "서버 상태 확인해 줘",
                     "그 문서 읽어줘", "파일명 검색해 줘.", "지난번 기획서 파일 검색해 줘.",
                     "최근에 게임 업데이트를 했어.", "인터넷에서 검색했어.", "웹 검색하지 마.",
                     "mio-test-secondary 서버 상태 검색해 줘."):
            with self.subTest(text=text):
                self.assertIsNone(classify_web(text))

    def test_mixed_requires_explicit_topic(self):
        intent = classify_web('1번 문서 읽고, 웹에서 "Godot Area2D" 찾아서 비교해 줘.')
        self.assertEqual(intent.query, "Godot Area2D")
        self.assertEqual(intent.local_request, "1번 문서 읽어줘")
        self.assertEqual(classify_web('1번 문서 읽고 웹에서 검색해 줘.').failure, "mixed")
        for text in (r"웹에서 C:\Users\sample.txt 검색해 줘.", "인터넷에서 password=fixture 검색해 줘.",
                     '내 문서 읽고 웹에서 "원문" 검색해 줘.',
                     '웹에서 alice@example.org 검색해 줘.'):
            self.assertIn(classify_web(text).failure, {"mixed", "private"})

    def test_real_package_format_and_bounded_evidence(self):
        raw = ("Found 2 search results:\n\n1. Python asyncio\n   URL: https://docs.python.org/3/library/asyncio.html\n"
               "   Summary: Library reference\n\n2. Other\n   URL: javascript:alert(1)\n   Summary: invalid\n")
        self.assertEqual(parse_search(raw)["results"], [{"id": 1, "domain": "docs.python.org", **hit()}])
        rows = [hit(f"https://example.org/{i}", snippet="가" * 360, title="x" * 160,
                    published="2026-11-24") for i in range(8)]
        first = rows[0]
        rows.insert(1, {**first, "url": first["url"] + "#anchor"})
        parsed = parse_search(json.dumps({"results": rows}, ensure_ascii=False))
        self.assertEqual(len(parsed["results"]), 5)
        self.assertEqual(parsed["results"][0]["published"], "2026-11-24")
        self.assertEqual(len({x["url"] for x in parsed["results"]}), 5)
        self.assertTrue(all(len(x["title"]) <= 130 and "url" not in x for x in model_evidence(parsed["results"])))

    def test_broken_urls_empty_and_provider_failures(self):
        for url in ("file:///tmp/file", "https://169.254.169.254/", "https://localhost/",
                    "https://user:password@example.org/", "https://example.org/?token=fake",
                    "https://127.0.0.1.nip.io:1234/"):
            self.assertEqual(parse_search(json.dumps({"results": [hit(url)]}))["status"], "invalid")
        for data, status in (('{"results":[]}', "no_results"), ("? bad", "invalid"),
                             ("No results were found for your search query. Could be bot detection", "unverified_empty"),
                             ("An error occurred while searching: error", "failure"),
                             ('{"status":"timeout"}', "timeout")):
            self.assertEqual(parse_search(data)["status"], status)

    def test_citations_are_bounded_and_never_uttered(self):
        data = {"claims": [{"text": "[appearance:reset] 판정 영역을 설명해.", "sources": [2, 2], "inference": True}],
                "local_summary": "지정 문서는 판정을 정리했어."}
        display, speech = format_claims(json.dumps(data), {2}, True)
        self.assertIn("[2]", display)
        self.assertIn("로컬 문서", display)
        self.assertIn("추론이야", speech)
        self.assertNotIn("[2]", speech)
        self.assertNotIn("appearance", display)
        self.assertEqual(format_claims("<think>draft</think>\n```json\n" + json.dumps(data) + "\n```", {2}, True), (display, speech))
        self.assertIsNone(format_claims(json.dumps(data), {1}, True))
        data["claims"][0]["text"] = "출처 https://made-up.example.com/"
        self.assertIsNone(format_claims(json.dumps(data), {2}, True))


class WebExecutionTests(unittest.IsolatedAsyncioTestCase):
    async def test_websocket_display_and_tts_use_different_text(self):
        async def output():
            yield {"type": "web_reply", "text": "검색에서 확인했어. [1]", "speech": "검색에서 확인했어."}

        config = TTSPreprocessorConfig(
            remove_special_char=False,
            translator_config={"translate_audio": False, "translate_provider": "deeplx"},
        )
        packets = [item async for item in tts_filter(config)(output)()]
        self.assertEqual(len(packets), 1)
        self.assertIn("[1]", packets[0].display_text.text)
        self.assertNotIn("[1]", packets[0].tts_text)
        self.assertIsNone(packets[0].actions.appearance)

    async def test_native_model_cannot_call_search_and_public_policy_is_bounded(self):
        registry = manager()
        client = SimpleNamespace(call_tool=AsyncMock(return_value={
            "content_items": [{"type": "text", "text": json.dumps({"results": [hit()]})}],
        }))
        executor = ToolExecutor(client, registry)
        self.assertEqual(registry.get_formatted_tools("OpenAI"), [])
        self.assertTrue((await executor.run_single_tool(SEARCH_ALIAS, "native", {"query": "local"}))[0])
        client.call_tool.assert_not_awaited()
        events = [event async for event in execute_search("Python asyncio", registry, executor)]
        client.call_tool.assert_awaited_once_with(server_name="mio_web", tool_name="search",
                                                 tool_args={"query": "Python asyncio", "max_results": 5})
        self.assertIn("sources", events[1])
        self.assertNotIn("snippet", events[1]["sources"][0])
        self.assertEqual(events[2]["status"], "ok")

    async def test_missing_timeout_failure_and_empty(self):
        no_tool = [event async for event in execute_search("public", None, None)]
        self.assertEqual(no_tool[-1]["status"], "unavailable")
        registry = manager()
        for result, expected in ((asyncio.TimeoutError(), "timeout"), (ConnectionError(), "failure"),
                                 ({"content_items": [{"type": "text", "text": '{"results":[]}'}]}, "no_results")):
            with self.subTest(expected=expected):
                rpc = AsyncMock(side_effect=result if isinstance(result, Exception) else None,
                                return_value=None if isinstance(result, Exception) else result)
                executor = ToolExecutor(SimpleNamespace(call_tool=rpc), registry)
                events = [event async for event in execute_search("public", registry, executor)]
                self.assertEqual(events[-1]["status"], expected)
                self.assertNotIn("sources", events[-2])


import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch

import httpx

import dev_mcp_tavily as tavily
from src.open_llm_vtuber.mcpp.web_search import answer_schema, classify_web, parse_search


TEST_KEY = "tvly-unit-test-only"


class TavilyRequestTests(IsolatedAsyncioTestCase):
    async def run_search(self, responder, **settings):
        calls = []

        def record(request):
            calls.append(request)
            return responder(request)

        async with httpx.AsyncClient(transport=httpx.MockTransport(record)) as client:
            result = await tavily.search_tavily(client, TEST_KEY, "public source", **settings)
        self.assertEqual(len(calls), 1)
        return result, calls[0]

    async def test_default_fields_and_sanitized_results(self):
        rows = [
            {"title": "Example", "url": "https://example.org/story", "score": 0.94,
             "content": "Excerpt", "published_date": "Tue, 11 Mar 2025 17:00:00 GMT",
             "raw_content": "unneeded data"},
            {"title": "Duplicate", "url": "https://example.org/story#part"},
            {"title": "Invalid", "url": "javascript:alert(1)"},
            {"title": "Key leak", "url": "https://example.org/" + TEST_KEY},
            {"title": "Another", "url": "https://example.org/other", "content": TEST_KEY},
        ]
        result, request = await self.run_search(lambda _: httpx.Response(200, json={
            "answer": "ignored answer", "api_key": TEST_KEY, "results": rows, "usage": {"credits": 1},
        }))
        self.assertEqual(str(request.url), tavily.SEARCH_URL)
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.headers["authorization"], "Bearer " + TEST_KEY)
        self.assertEqual(request.headers["content-type"], "application/json")
        self.assertEqual(json.loads(request.content), {
            "query": "public source", "search_depth": "basic", "topic": "general", "max_results": 5,
            "chunks_per_source": 2, "include_answer": False, "include_raw_content": False,
            "include_images": False, "include_usage": True, "safe_search": True, "include_published_date": True,
        })
        raw = json.dumps(result)
        self.assertNotIn(TEST_KEY, raw)
        self.assertNotIn("ignored answer", raw)
        self.assertNotIn("raw_content", raw)
        parsed = parse_search(raw)
        self.assertEqual(parsed["credits"], 1)
        self.assertEqual(len(parsed["results"]), 2)
        self.assertEqual(parsed["results"][0]["score"], 0.94)
        self.assertEqual(parsed["results"][0]["published"], "2025-03-11")

    async def test_news_period_and_domain_options(self):
        result, request = await self.run_search(
            lambda _: httpx.Response(200, json={"results": [], "usage": {"credits": 1}}),
            topic="news", time_range="week", include_domains=["docs.example.org"], exclude_domains=["forum.example.org"],
        )
        sent = json.loads(request.content)
        for key, value in {
            "topic": "news", "time_range": "week", "filter_by_published_date": True,
            "include_domains": ["docs.example.org"], "exclude_domains": ["forum.example.org"],
        }.items():
            self.assertEqual(sent[key], value)
        self.assertEqual(parse_search(json.dumps(result)), {"status": "no_results", "credits": 1})
        _, dated = await self.run_search(lambda _: httpx.Response(200, json={"results": []}),
                                         start_date="2025-01-01", end_date="2025-01-15")
        self.assertEqual(json.loads(dated.content)["end_date"], "2025-01-15")
        self.assertNotIn("time_range", json.loads(dated.content))

    async def test_http_errors_are_distinct_and_have_no_retry_or_body(self):
        for code, status in {
            401: "authentication", 429: "rate_limit", 432: "usage_limit", 433: "billing_limit",
            500: "server_error", 503: "server_error", 307: "failure",
        }.items():
            with self.subTest(code=code):
                result, _ = await self.run_search(lambda _: httpx.Response(
                    code, text=TEST_KEY, headers={"Location": "https://example.com/elsewhere"},
                ))
                self.assertEqual(result, {"status": status})
                self.assertEqual(parse_search(json.dumps(result)), result)

    async def test_timeout_invalid_json_and_connect_error(self):
        def timeout(request):
            raise httpx.ReadTimeout(TEST_KEY, request=request)

        def connect(request):
            raise httpx.ConnectError(TEST_KEY, request=request)

        for responder, status in (
            (timeout, "timeout"), (connect, "failure"),
            (lambda _: httpx.Response(200, content=b"not JSON"), "invalid_json"),
            (lambda _: httpx.Response(200, json={"results": None}), "invalid"),
        ):
            result, _ = await self.run_search(responder)
            self.assertEqual(result, {"status": status})

    async def test_missing_key_and_invalid_filters_never_call_provider(self):
        def fail(_):
            self.fail("No request expected")

        async with httpx.AsyncClient(transport=httpx.MockTransport(fail)) as client:
            self.assertEqual(await tavily.search_tavily(client, None, "public"), {"status": "missing_key"})
            self.assertEqual(await tavily.search_tavily(client, TEST_KEY, "public", include_domains=["localhost"]),
                             {"status": "filters"})
            self.assertEqual(await tavily.search_tavily(client, TEST_KEY, TEST_KEY), {"status": "private"})


class TavilyFiltersTests(TestCase):
    def test_model_schema_caps_claims_and_limits_references_to_evidence(self):
        plain = answer_schema({1, 3}, False)
        claims = plain["properties"]["claims"]
        self.assertEqual(claims["maxItems"], 3)
        self.assertEqual(claims["items"]["properties"]["sources"]["items"]["enum"], [1, 3])
        self.assertNotIn("local_summary", plain["properties"])
        self.assertIn("local_summary", answer_schema({1}, True)["required"])

    def test_news_and_dates_in_korean_requests(self):
        news = classify_web("최근 7일 AI 뉴스 웹에서 검색해 줘.")
        self.assertEqual(news.query, "AI 뉴스")
        self.assertEqual(news.filters, {"topic": "news", "time_range": "week"})
        dates = classify_web("웹에서 2025-11-15부터 2025-12-01까지 과학 뉴스 검색해 줘.")
        self.assertEqual(dates.filters, {"topic": "news", "start_date": "2025-11-15", "end_date": "2025-12-01"})
        self.assertEqual(classify_web("웹에서 2025-12-01~2025-11-15 과학 뉴스 검색해 줘.").failure, "filters")

    def test_public_domains_and_mixed_input(self):
        direct = classify_web("웹에서 Python 공식 문서 site:docs.python.org -site:reddit.com 검색해 줘.")
        self.assertEqual(direct.query, "Python 공식 문서")
        self.assertEqual(direct.filters, {"include_domains": ["docs.python.org"], "exclude_domains": ["reddit.com"]})
        natural = classify_web("웹에서 docs.python.org에서만 Python 공식 문서 찾아줘.")
        self.assertEqual(natural.filters, {"include_domains": ["docs.python.org"]})
        self.assertTrue(classify_web("Python 공식 사이트를 찾아줘.").query)
        mixed = classify_web('첫 번째 문서 읽고, 웹에서 "Godot 공식 문서 site:docs.godotengine.org" 찾아서 비교해 줘.')
        self.assertEqual(mixed.query, "Godot 공식 문서")
        self.assertEqual(mixed.filters, {"include_domains": ["docs.godotengine.org"]})
        self.assertEqual(mixed.local_request, "첫 번째 문서 읽어줘")

    def test_only_tavily_key_is_loaded_and_process_override_is_respected(self):
        with TemporaryDirectory() as temp:
            file = Path(temp) / ".env"
            file.write_text("MIO_TAVILY_API_KEY=fixture-credential\nMIO_GEMINI_API_KEY=unrelated\n", encoding="utf-8")
            with patch.object(tavily, "ENV_FILE", file), patch.dict(tavily.os.environ, {}, clear=True):
                self.assertEqual(tavily.load_tavily_key(), "fixture-credential")
                self.assertNotIn("MIO_GEMINI_API_KEY", tavily.os.environ)
                with patch.dict(tavily.os.environ, {tavily.KEY_NAME: ""}):
                    self.assertIsNone(tavily.load_tavily_key())


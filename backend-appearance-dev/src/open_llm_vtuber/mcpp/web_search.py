"""Deterministic, read-only web lookup and evidence validation."""

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html import unescape
from ipaddress import ip_address
import json
import re
from urllib.parse import parse_qsl, urlsplit
from uuid import uuid4

from loguru import logger

from .file_dialogue import clean_file_summary
from .local_files import _CREDENTIAL_CONTENT, contains_path

SEARCH_SERVER = "mio_web"
SEARCH_ALIAS = "mio_web__search"
MAX_RESULTS = 5
_MAX_EVIDENCE_BYTES = 2400
_WEB = re.compile(r"(?:인터넷|웹|온라인|외부)\s*(?:에서|으로|검색)|웹\s*검색")
_REQUEST = re.compile(
    r"(?:검색|찾아|조사|알려|확인|조회|비교)(?:해|봐|서)?\s*(?:줘|주세요|줄래|줄\s*수)"
    r"|(?:검색해|찾아|조사해|알려|확인해|조회해|비교해)[.!? ]*$|있는지|\?\s*$"
)
_SEARCH_COMMAND = re.compile(r"검색(?:해\s*(?:줘|주세요|봐)?|을\s*부탁해)[.!? ]*$")
_CURRENT = re.compile(
    r"최신.{0,70}(?:알려|찾아|검색|조사|확인)|최근.{0,32}(?:출시|업데이트|소식|패치|뉴스)"
    r"|(?:오늘|지난\s*주|이번\s*주).{0,32}뉴스"
    r"|공식\s*(?:개발\s*)?(?:문서|자료|사이트|홈페이지).{0,30}(?:찾아|검색)"
)
_PRIVATE_FILE = re.compile(
    r"(?:로컬|내|이|그|첨부(?:한|된)?|[0-9]+\s*번|첫\s*번째)\s*(?:파일|문서|자료)"
    r"|(?:문서|파일)(?:를|을)?\s*(?:읽어|읽고|열어|열고)"
    r"|파일(?:명|\s*(?:검색|목록|찾아))|폴더|\.(?:txt|md|docx|pdf)\b", re.I,
)
_SECRET_NAME = re.compile(
    r"(?:^|\s)\.(?:env|ssh|aws)(?:\b|/)|\b(?:id_rsa|id_ed25519)\b|"
    r"(?:비밀번호|인증\s*정보|개인\s*경로|비밀키|원문|본문|위\s*내용|위\s*자료)", re.I,
)
_LOCAL_SERVICE = re.compile(r"\b(?:mio[-_]test(?:[-_]secondary)?|localhost)\b|\b(?:\d{1,3}\.){3}\d{1,3}\b", re.I)
_PUBLIC_CLAUSE = re.compile(r'(?:공개(?:된)?\s*주제\s*[:：]?\s*|(?:웹|인터넷|온라인|외부)\s*에서\s*)["“]([^"”\r\n]{1,160})["”]')
_TAG = re.compile(r"<[^>]*>")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")
_HOST = re.compile(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.I)
_UNSAFE_PARAM = re.compile(r"password|secret|token|api[-_]?key|credential|signature|auth", re.I)
_SITE = re.compile(r"(?<![\w-])(-?)site\s*:\s*([^\s,;!?]+)", re.I)
_DOMAIN_REQUEST = re.compile(
    r"(?<![\w.])([a-z0-9-]+(?:\.[a-z0-9-]+)+)\s*(?:도메인\s*)?"
    r"(에서만|포함하고|포함해서|제외하고|제외해서|빼고)", re.I,
)
_DATE_SPAN = re.compile(r"(\d{4}-\d{2}-\d{2})\s*(?:~|～|–|부터)\s*(\d{4}-\d{2}-\d{2})(?:\s*까지)?")
_DATE_BOUND = re.compile(r"(\d{4}-\d{2}-\d{2})\s*(이후|이전|부터|까지)")
_RECENT_DAYS = re.compile(r"(?:최근|지난)\s*(\d{1,4})\s*일(?!\d)")
_TIME_RANGES = (
    ("day", re.compile(r"오늘|최근\s*하루|지난\s*24\s*시간")),
    ("week", re.compile(r"최근\s*(?:한|1)\s*주|지난\s*(?:한|1)?\s*주|이번\s*주")),
    ("month", re.compile(r"최근\s*(?:한|1)\s*(?:달|개월)|지난\s*(?:한|1)\s*(?:달|개월)")),
    ("year", re.compile(r"최근\s*(?:한|1)\s*년|지난\s*(?:한|1)\s*년")),
)

FAILURES = {
    "private": "개인 경로나 인증정보는 웹에 보낼 수 없어. 공개 검색어만 따로 알려 줘.",
    "query": "웹에서 찾을 주제를 알려 줘.",
    "mixed": "로컬 문서와 비교할 공개 주제를 따옴표로 구분해 알려 줘.",
    "unavailable": "지금은 사용할 수 있는 웹 검색 도구가 연결되어 있지 않아.",
    "timeout": "웹 검색 응답 시간이 초과됐어.",
    "failure": "웹 검색 서버에서 응답을 확인하지 못했어.",
    "unverified_empty": "검색 서버가 결과를 반환하지 않았어. 검색이 차단됐는지 실제로 결과가 없는지는 확인할 수 없어.",
    "no_results": "검색 결과가 없었어.",
    "invalid": "웹 검색에서 사용할 수 있는 결과를 받지 못했어.",
    "invalid_json": "Tavily 응답을 읽을 수 있는 형식으로 받지 못했어.",
    "filters": "검색 기간이나 도메인을 확인해 줘. 날짜는 YYYY-MM-DD, 도메인은 site:example.org 형식으로 알려 줘.",
    "missing_key": "개발 서버에 Tavily 검색 키가 설정되어 있지 않아.",
    "authentication": "Tavily에서 검색 키를 인증하지 못했어.",
    "rate_limit": "Tavily의 요청 빈도 한도에 도달했어. 잠시 뒤 다시 요청해 줘.",
    "usage_limit": "Tavily 검색 사용량 한도에 도달했어.",
    "billing_limit": "Tavily 검색 결제 한도에 도달했어.",
    "server_error": "Tavily 서버에서 오류가 발생해 검색 결과를 받지 못했어.",
}


@dataclass(frozen=True)
class WebIntent:
    query: str | None
    local_request: str | None = None
    failure: str | None = None
    filters: dict = field(default_factory=dict)


def validate_search_filters(
    topic="general", time_range=None, start_date=None, end_date=None, include_domains=None, exclude_domains=None,
):
    if topic not in ("general", "news") or (time_range is not None and time_range not in ("day", "week", "month", "year")):
        raise ValueError("Invalid topic or time range")
    if time_range and (start_date or end_date):
        raise ValueError("Only one period format can be used")
    for value in (start_date, end_date):
        if value is not None and (not isinstance(value, str) or date.fromisoformat(value).isoformat() != value):
            raise ValueError("Expected an ISO date")
    if start_date and end_date and start_date > end_date:
        raise ValueError("Inverted date range")
    result = {key: value for key, value in (
        ("topic", topic if topic != "general" else None),
        ("time_range", time_range), ("start_date", start_date), ("end_date", end_date),
    ) if value is not None}
    for key, domains in (("include_domains", include_domains), ("exclude_domains", exclude_domains)):
        if domains is None:
            continue
        if not isinstance(domains, (tuple, list)) or len(domains) > 10:
            raise ValueError("Too many domains")
        unique = []
        for domain in domains:
            link = (_url("https://" + domain) if isinstance(domain, str) and _HOST.fullmatch(domain)
                    and not domain.rsplit(".", 1)[-1].isdigit() else None)
            if not link:
                raise ValueError("Expected a public domain")
            if link[1] not in unique:
                unique.append(link[1])
        if unique:
            result[key] = unique
    if set(result.get("include_domains", ())) & set(result.get("exclude_domains", ())):
        raise ValueError("A domain cannot be both included and excluded")
    return result


def _search_intent(query, local_request=None):
    if not _safe_query(query):
        return WebIntent(None, failure="private")
    includes, excludes = [], []
    for exclude, domain in _SITE.findall(query):
        (excludes if exclude else includes).append(domain.rstrip("."))
    query = _SITE.sub(" ", query)
    for domain, direction in _DOMAIN_REQUEST.findall(query):
        (excludes if direction.startswith(("제외", "빼고")) else includes).append(domain)
    query = _DOMAIN_REQUEST.sub(" ", query)
    topic = "news" if re.search(r"뉴스|속보|보도|최신.{0,40}소식", query) else "general"
    time_range = start = end = None
    span = _DATE_SPAN.search(query)
    try:
        if span:
            start, end = span.groups()
            query = _DATE_SPAN.sub(" ", query)
        else:
            for stamp, direction in _DATE_BOUND.findall(query):
                if direction in ("이후", "부터"):
                    start = stamp
                else:
                    end = stamp
            query = _DATE_BOUND.sub(" ", query)
        if not start and not end:
            days = _RECENT_DAYS.search(query)
            if days:
                count = int(days[1])
                if not 1 <= count <= 3660:
                    raise ValueError("Invalid day count")
                time_range = {1: "day", 7: "week", 30: "month", 365: "year"}.get(count)
                if time_range is None:
                    today = datetime.now(timezone(timedelta(hours=9))).date()
                    start, end = (today - timedelta(days=count - 1)).isoformat(), today.isoformat()
                query = _RECENT_DAYS.sub(" ", query)
            else:
                for name, pattern in _TIME_RANGES:
                    if pattern.search(query):
                        time_range = name
                        query = pattern.sub(" ", query)
                        break
                if not time_range and topic == "news" and re.search(r"최신|최근", query):
                    time_range = "week"
        filters = validate_search_filters(topic, time_range, start, end, includes, excludes)
    except ValueError:
        return WebIntent(None, failure="filters")
    query = " ".join(query.split()).strip(" \"“”.,!?")
    return WebIntent(query, local_request, filters=filters) if len(query) >= 2 else WebIntent(None, failure="query")


def classify_web(text: str) -> WebIntent | None:
    if re.search(r"라는\s*(?:표현|문장)|무슨\s*뜻|번역해|상황극|검색\s*(?:하지\s*마|없이)", text):
        return None
    explicit = _WEB.search(text)
    current = _CURRENT.search(text) or (_DATE_SPAN.search(text) and re.search(r"뉴스|속보|보도", text))
    if not explicit and _LOCAL_SERVICE.search(text):
        return None
    if not (((current or explicit) and _REQUEST.search(text)) or
            (_SEARCH_COMMAND.search(text) and not _PRIVATE_FILE.search(text))):
        return None
    if _PRIVATE_FILE.search(text):
        if not explicit:
            return None
        public = _PUBLIC_CLAUSE.search(text)
        if not public:
            return WebIntent(None, failure="mixed")
        query = public[1].strip()
        local = text[:min(explicit.start(), public.start())].strip(" ,.;")
        local = re.sub(r"[,;]?\s*공개(?:된)?\s*주제.*$", "", local).strip(" ,.;")
        local = re.sub(r"\s*(?:읽고|열고)\s*$", " 읽어줘", local)
        if not _PRIVATE_FILE.search(local):
            return WebIntent(None, failure="mixed")
        if _PRIVATE_FILE.search(query) or not _safe_query(query):
            return WebIntent(None, failure="private")
        return _search_intent(query, local)
    if not _safe_query(text):
        return WebIntent(None, failure="private")
    query = re.sub(r"^(?:미오야?[, ]+)\s*", "", text.strip())
    query = _WEB.sub(" ", query)
    query = re.sub(r"(?:을|를)?\s*(?:검색|찾아|조사|확인|조회|알려)(?:해|봐|줘|주세요|해줘|해\s*줘|봐\s*줘|줘요|\s*줘)*[.!? ]*$", "", query)
    query = " ".join(query.split()).strip(" \"“”.,!?")
    return _search_intent(query) if len(query) >= 2 else WebIntent(None, failure="query")


def _safe_query(text):
    return (
        isinstance(text, str) and 0 < len(text) <= 240
        and "/" not in text and "\\" not in text and not contains_path(text) and not _CONTROL.search(text)
        and not _SECRET_NAME.search(text) and not _LOCAL_SERVICE.search(text) and not _CREDENTIAL_CONTENT.search(text)
        and not re.search(r"[\w.+-]+@[\w.-]+\.[a-z]{2,}|\b[A-Za-z0-9_-]{32,}\b|\btvly-[A-Za-z0-9_-]+|(?:\btoken|토큰)\s*[:=]", text, re.I)
    )


def _url(value):
    if not isinstance(value, str) or len(value) > 1500:
        return None
    value = value.strip()
    if re.search(r'[\s<>"\\]', value) or _CONTROL.search(value):
        return None
    try:
        parsed = urlsplit(value)
        host = parsed.hostname or ""
        if (parsed.scheme not in {"https", "http"} or parsed.username is not None
                or parsed.password is not None or parsed.port not in (None, 80, 443)
                or any(_UNSAFE_PARAM.search(k) for k, _ in parse_qsl(parsed.query, max_num_fields=64))):
            return None
        try:
            if not ip_address(host).is_global:
                return None
        except ValueError:
            if not _HOST.fullmatch(host) or host.endswith((".localhost", ".local", ".internal", ".test", ".onion")):
                return None
            if host.rsplit(".", 1)[-1].isdigit():
                return None
    except ValueError:
        return None
    identity = (host, parsed.port, parsed.path.rstrip("/") or "/", parsed.query)
    return value, host, identity


def _value(text, limit):
    if not isinstance(text, str):
        return ""
    text = _TAG.sub(" ", unescape(text))
    return " ".join(_CONTROL.sub(" ", text).split())[:limit]


def _published_date(value):
    if not isinstance(value, str) or len(value) > 80:
        return None
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        pass
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        pass
    try:
        return parsedate_to_datetime(value).date().isoformat()
    except (TypeError, ValueError, OverflowError):
        return None


def parse_search(text):
    if not isinstance(text, str) or len(text) > 20_000:
        return {"status": "invalid"}
    if text.startswith("No results were found for your search query."):
        # Upstream 0.1.1 combines an empty SERP, network errors and bot challenges.
        return {"status": "unverified_empty"}
    if text.startswith("An error occurred while searching:"):
        return {"status": "failure"}
    raw = []
    usage = {}
    if re.match(r"^Found [0-9]+ search results:\s*", text):
        for block in re.split(r"(?m)^(?=[0-9]+\. )", text)[1:]:
            hit = re.fullmatch(r"(?s)[0-9]+\. ([^\n]+)\n\s*URL: ([^\n]+)\n\s*Summary:[ \t]*([^\n]*)\s*", block)
            if hit:
                raw.append({"title": hit[1], "url": hit[2], "snippet": hit[3]})
    else:
        try:
            value = json.loads(text)
        except (ValueError, RecursionError):
            return {"status": "invalid"}
        if not isinstance(value, dict):
            return {"status": "invalid"}
        status = value.get("status")
        credits = value.get("usage", {}).get("credits") if isinstance(value.get("usage"), dict) else None
        if type(credits) is int and credits >= 0:
            usage["credits"] = credits
        if isinstance(status, str) and status in FAILURES:
            return {"status": status, **usage}
        raw = value.get("results")
        if raw == []:
            return {"status": "no_results", **usage}
        if not isinstance(raw, list):
            return {"status": "invalid"}
    results = []
    seen = set()
    for item in raw[:30]:
        if not isinstance(item, dict):
            continue
        link = _url(item.get("url"))
        title = _value(item.get("title"), 130)
        if not link or not title or link[2] in seen:
            continue
        seen.add(link[2])
        row = {"id": len(results) + 1, "url": link[0], "domain": link[1], "title": title,
               "snippet": _value(item.get("snippet"), 360)}
        score = item.get("score")
        if type(score) in (int, float) and 0 <= score <= 1:
            row["score"] = score
        for key in ("published", "updated"):
            declared = re.search(rf"\b{key}\s*:\s*(\d{{4}}-\d{{2}}-\d{{2}})\b", row["snippet"], re.I)
            stamp = _published_date(item.get(key) or (declared[1] if declared else None))
            if stamp:
                row[key] = stamp
        results.append(row)
        if len(results) == MAX_RESULTS:
            break
    return {"status": "ok", "results": results, **usage} if results else {"status": "invalid", **usage}


def model_evidence(results):
    # The model only sees bounded evidence and numeric IDs. URLs remain in the application.
    evidence = []
    budget = _MAX_EVIDENCE_BYTES
    for hit in results:
        entry = {key: hit[key] for key in ("id", "title", "domain", "published", "updated") if key in hit}
        entry["snippet"] = hit["snippet"].encode()[:min(360, max(0, budget))].decode(errors="ignore")
        cost = len(json.dumps(entry, ensure_ascii=False).encode())
        if cost > budget:
            break
        evidence.append(entry)
        budget -= cost
    return evidence


def answer_schema(source_ids, local):
    properties = {
        "claims": {
            "type": "array", "minItems": 1, "maxItems": 3,
            "items": {
                "type": "object", "additionalProperties": False,
                "properties": {
                    "text": {"type": "string", "maxLength": 190},
                    "sources": {"type": "array", "minItems": 1, "maxItems": MAX_RESULTS,
                                "items": {"type": "integer", "enum": sorted(source_ids)}},
                    "inference": {"type": "boolean"},
                },
                "required": ["text", "sources", "inference"],
            },
        },
    }
    if local:
        properties["local_summary"] = {"type": "string", "maxLength": 190}
    return {"type": "object", "additionalProperties": False,
            "properties": properties, "required": list(properties)}


def format_claims(reply, index, local):
    if not isinstance(reply, str):
        return None
    reply = re.sub(r"<think>.*?(?:</think>|$)", "", reply, flags=re.I | re.S).strip()
    fenced = re.fullmatch(r"```(?:json)?\s*(\{[\s\S]*\})\s*```", reply, re.I)
    try:
        value = json.loads(fenced[1] if fenced else reply)
    except (ValueError, RecursionError):
        return None
    if not isinstance(value, dict):
        return None
    claims = value.get("claims")
    if not isinstance(claims, list) or not 1 <= len(claims) <= 4:
        return None
    lines = []
    for claim in claims:
        if not isinstance(claim, dict) or not isinstance(claim.get("text"), str):
            return None
        text = clean_file_summary(claim["text"])
        ids = claim.get("sources")
        if (not text or len(text) > 270 or re.search(r"\bwww\.", text, re.I)
                or not isinstance(ids, list) or not 1 <= len(ids) <= MAX_RESULTS):
            return None
        if not all(type(i) is int and i in index for i in ids) or type(claim.get("inference")) is not bool:
            return None
        label = "추론이야. " if claim["inference"] else ""
        lines.append((label + text, tuple(dict.fromkeys(ids))))
    if local:
        raw_local = value.get("local_summary")
        if not isinstance(raw_local, str):
            return None
        local_text = clean_file_summary(raw_local)
        if not local_text or len(local_text) > 300:
            return None
        lines.insert(0, ("로컬 문서에서 읽은 부분이야. " + local_text, ()))
        prefix = "웹 검색 결과를 보면 "
        lines[1] = (prefix + lines[1][0], lines[1][1])
    speech = "\n".join(text for text, _ in lines)
    display = "\n".join(text + "".join(f" [{i}]" for i in ids) for text, ids in lines)
    return display, speech


async def execute_search(query, manager, executor, filters=None):
    tool = manager.tools.get(SEARCH_ALIAS) if manager else None
    properties = tool.input_schema.get("properties", {}) if tool else {}
    required = tool.input_schema.get("required", []) if tool else []
    arguments = {"query": query, "max_results": MAX_RESULTS, **(filters or {})}
    if not (executor and tool and tool.related_server == SEARCH_SERVER and tool.tool_name == "search"
            and isinstance(properties, dict)
            and all(isinstance(properties.get(key), dict) and properties[key].get("type") == kind
                    for key, kind in (("query", "string"), ("max_results", "integer")))
            and isinstance(required, list) and all(isinstance(key, str) and key in arguments for key in required)
            and arguments.keys() <= properties.keys()):
        yield {"status": "unavailable"}
        return
    if not _safe_query(query):
        yield {"status": "private"}
        return
    call_id = f"web_{uuid4().hex}"
    event = {"type": "tool_call_status", "tool_id": call_id, "tool_name": SEARCH_ALIAS}
    yield {**event, "status": "running", "content": "웹 검색 중", "timestamp": datetime.now(timezone.utc).isoformat()}
    error, text, meta, _ = await executor.run_single_tool(
        SEARCH_ALIAS, call_id, arguments, timeout=18, allow_search=True,
    )
    result = {"status": "timeout" if meta.get("lookup_error") == "timeout" else "failure"} if error else parse_search(text)
    status = result["status"]
    if "credits" in result:
        logger.bind(public_web_query=True).info("Tavily search credits used: {}", result["credits"])
    update = {
        **event, "status": "completed" if status in {"ok", "no_results"} else "error",
        "lookup_status": status,
        "content": "웹 검색 완료" if status == "ok" else FAILURES[status],
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    if status == "ok":
        update["sources"] = [{k: v for k, v in item.items() if k != "snippet"} for item in result["results"]]
    yield update
    yield result


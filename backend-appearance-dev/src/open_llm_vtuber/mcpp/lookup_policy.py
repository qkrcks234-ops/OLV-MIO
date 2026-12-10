"""Resolve explicit read requests against the discovered MCP catalog."""

from dataclasses import dataclass
from datetime import datetime, timedelta
import json
import re

from .tool_manager import ToolManager


UNAVAILABLE = "지금은 그 정보를 확인할 수 있는 도구가 연결되어 있지 않아."
FAILURES = {
    "timeout": "조회 요청을 보냈는데 응답 시간이 초과됐어.",
    "invalid": "조회 응답에서 확인할 수 있는 값을 받지 못했어.",
    "error": "조회 도구를 실행하는 중에 문제가 생겼어.",
}

_TIME = re.compile(r"몇\s*시(?!간|에)|(?:현재|지금|서울|한국)\s*(?:의\s*)?(?:시각|시간|날짜)|오늘\s*(?:날짜|며칠|몇\s*월)")
_STATUS = re.compile(r"서버(?:의|가|는|이)?\s*(?:현재\s*)?(?:상태|정상|작동\s*여부|살아\s*있)")
_FILE = re.compile(r"파일.{0,70}(?:존재|내용|있(?:어|는지|나요|니)|열어|읽어)|(?:존재|내용).{0,25}파일")
_SEARCH = re.compile(r"(?:웹|인터넷|외부)\s*(?:에서\s*)?검색|검색(?:해|해서|해\s*줘)|최신.{1,55}(?:확인|알려|조회|찾아)")
_APPEARANCE = re.compile(
    r"파자마|잠옷|후드|팔짱|눈\s*색|복장|외형|의상|오드아이"
)
_APPEARANCE_CHANGE = re.compile(r"입[어고]|갈아입|내려|써\s*줘|쓰고|바꿔|바꾸|끼(?:고|워)|껴|풀어|초기화|원래대로|돌려")
_TURN_SEPARATORS = re.compile(
    r'"[^"]*"|“[^”]*”|[,;]\s*(?:그리고\s*)?|\s+그리고\s+|'
    r'(찾아\s*주고|검색하고|찾고|읽고|입고|끼고|바꾸고|해\s*주고)\s*'
)
_SEPARATOR_REQUESTS = {
    "찾아주고": "찾아 줘", "검색하고": "검색해 줘", "찾고": "찾아 줘", "읽고": "읽어 줘",
    "입고": "입어 줘", "끼고": "껴 줘", "바꾸고": "바꿔 줘", "해주고": "해 줘",
}
_PLAIN = re.compile(
    r"(?:미오[,\s]+)?(?:안녕(?:해|하세요)?|오늘\s*뭐\s*했어|같이\s*이야기하자|웃어\s*봐|미소\s*지어\s*줘)[.!? ]*"
)


@dataclass(frozen=True)
class LookupIntent:
    kind: str
    appearance: bool
    target: str | None = None


@dataclass(frozen=True)
class LookupTool:
    alias: str
    arguments: dict


def is_plain_dialogue(text: str) -> bool:
    return _PLAIN.fullmatch(text.strip()) is not None


def split_lookup_appearance(text: str):
    """Yield separate clauses where only one requests an appearance change."""
    if not (_APPEARANCE.search(text) and _APPEARANCE_CHANGE.search(text)):
        return
    for separator in _TURN_SEPARATORS.finditer(text):
        if separator[0].startswith(('"', "“")):
            continue
        left = text[:separator.start()].strip(" ,;")
        if separator[1]:
            left += _SEPARATOR_REQUESTS[re.sub(r"\s+", "", separator[1])]
        right = text[separator.end():].strip(" ,;")
        left_changes = bool(_APPEARANCE.search(left) and _APPEARANCE_CHANGE.search(left))
        right_changes = bool(_APPEARANCE.search(right) and _APPEARANCE_CHANGE.search(right))
        if left and right and left_changes != right_changes:
            yield (right, left) if left_changes else (left, right)


def classify_lookup(text: str) -> LookupIntent | None:
    """Recognize explicit lookups, leaving other conversation to the agent."""
    if re.search(r"라는\s*(?:표현|문장)|무슨\s*뜻|번역해|상황극", text):
        return None
    appearance = bool(_APPEARANCE.search(text) and _APPEARANCE_CHANGE.search(text))
    # A preceding appearance clause should not be mistaken for a server name
    # or a location, as in “파자마 입고 현재 서버 상태도 확인해 줘.”
    query = text
    for boundary in re.finditer(r"[,.;]\s*(?:그리고\s*)?|(?:입고|내리고|쓰고|바꾸고|끼고|해\s*주고)\s*", text):
        prior = text[:boundary.start()]
        if _APPEARANCE.search(prior) and _APPEARANCE_CHANGE.search(text[:boundary.end()]):
            later = text[boundary.end():]
            if _TIME.search(later) or _STATUS.search(later):
                query = later
                break
    kinds = [
        kind for kind, pattern in (
            ("clock", _TIME), ("status", _STATUS), ("file", _FILE), ("search", _SEARCH)
        ) if pattern.search(query)
    ]
    if not kinds:
        return None
    if len(kinds) > 1:
        return LookupIntent("unsupported", appearance)
    kind = kinds[0]
    if kind == "clock":
        match = _TIME.search(query)
        prefix = re.sub(r"^\s*(?:(?:미오야?|누나)[,\s]+)?", "", query[:match.start()])
        if not re.fullmatch(r"(?:(?:지금|현재|오늘|서울(?:은|의)?|한국(?:은|의)?|우리나라(?:는|의)?)\s*)*[, ]*", prefix):
            return LookupIntent("unsupported", appearance)
        return LookupIntent("date" if re.search(r"날짜|며칠|몇\s*월", match[0]) else "clock", appearance)
    if kind == "status":
        match = _STATUS.search(query)
        subject = re.sub(r"^(?:미오야?[,\s]+)?\s*(?:(?:현재|지금)\s+)*", "", query[:match.start()]).strip()
        subject = subject.rstrip(" ,")
        named = re.fullmatch(r"(?P<id>[a-zA-Z][a-zA-Z0-9_-]*)(?:\s+(?:(?:기본|보조)\s+)?테스트)?", subject)
        if named:
            target = named["id"].lower().replace("-", "_")
        elif re.fullmatch(r"보조(?:\s+테스트)?", subject):
            target = "mio_test_secondary"
        elif subject in {"", "테스트", "기본", "기본 테스트"}:
            target = "mio_test"
        else:
            return LookupIntent("unsupported", appearance)
        return LookupIntent(kind, appearance, target)
    return LookupIntent(kind, appearance)


def resolve_lookup(intent: LookupIntent, manager: ToolManager | None) -> LookupTool | None:
    if not manager:
        return None
    # These are validated read interfaces. A tool's description cannot grant it
    # a lookup capability, and unconfigured file/search requests stay closed.
    name = {"clock": "get_current_time", "date": "get_current_time", "status": "get_test_status"}.get(intent.kind)
    if not name:
        return None
    candidates = []
    for alias, tool in manager.tools.items():
        if tool.tool_name != name:
            continue
        if intent.kind == "status" and tool.related_server.replace("-", "_") != intent.target:
            continue
        schema = tool.input_schema
        properties = schema.get("properties", {})
        required = schema.get("required", [])
        if not isinstance(properties, dict) or not isinstance(required, list) or not all(
            isinstance(key, str) for key in required
        ):
            continue
        args = {"timezone": "Asia/Seoul"} if intent.kind != "status" and "timezone" in properties else {}
        if set(required) <= args.keys():
            candidates.append(LookupTool(alias, args))
    return candidates[0] if len(candidates) == 1 else None


def verify_lookup(intent: LookupIntent, text: str) -> dict | None:
    """Return only recognized fields, excluding free-form tool text."""
    if not isinstance(text, str) or len(text) > 4096:
        return None
    try:
        value = json.loads(text)
    except (ValueError, RecursionError):
        return None
    if not isinstance(value, dict):
        return None
    if intent.kind == "status":
        server = value.get("server")
        status = value.get("status")
        if (
            isinstance(server, str)
            and server.replace("-", "_") == intent.target
            and isinstance(status, str) and status in {"ok", "down", "degraded"}
        ):
            return {"server": server, "status": status}
        return None
    if value.get("timezone") != "Asia/Seoul" or not isinstance(value.get("datetime"), str):
        return None
    try:
        stamp = datetime.fromisoformat(value["datetime"])
    except ValueError:
        return None
    if stamp.utcoffset() != timedelta(hours=9):
        return None
    return {"timezone": "Asia/Seoul", "datetime": stamp.isoformat(timespec="seconds")}


def lookup_sentence(intent: LookupIntent, result: dict) -> str:
    if intent.kind == "status":
        label = {
            "mio_test": "기본 테스트 서버", "mio_test_secondary": "보조 테스트 서버",
        }.get(intent.target, result["server"])
        status = {"ok": "정상이야", "down": "응답이 없는 상태야", "degraded": "일부 기능이 저하된 상태야"}
        return f"{label}는 {status[result['status']]}."
    stamp = datetime.fromisoformat(result["datetime"])
    if intent.kind == "date":
        return f"서울 기준으로 {stamp.year}년 {stamp.month}월 {stamp.day}일이야."
    return f"서울은 지금 {stamp.hour}시 {stamp.minute}분이야."

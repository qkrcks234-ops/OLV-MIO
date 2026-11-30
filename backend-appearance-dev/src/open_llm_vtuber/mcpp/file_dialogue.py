"""Explicit file requests and per-conversation references."""

from contextlib import aclosing
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import re
from uuid import uuid4

from .local_files import EXTENSIONS, MAX_RESULTS, contains_path
from .types import ToolCallFunctionObject, ToolCallObject
from ..utils.appearance_tags import strip_appearance_tags


_FILE_HINT = re.compile(r"파일|문서|기획서|보고서|자료|버전|폴더|\.(?:txt|md|docx|pdf)\b", re.I)
_FIND = re.compile(r"찾아|찾기|검색|존재|있는지|있어\?")
_READ = re.compile(r"읽어|읽기|열어|내용|요약|핵심|정리|비교|차이|페이지|이어서")
_REFERENCE = re.compile(r"그\s*(?:문서|파일|자료|거)|이\s*(?:문서|파일|자료)|두\s*버전|다음\s*(?:페이지|부분)|이어서")
_NUMBER = re.compile(r"(?<!\d)(\d{1,2})\s*번")
_EXT = re.compile(r"\b(txt|md|docx|pdf)\b", re.I)
_SUFFIX = re.compile(r"\.(?=[a-z0-9]*[a-z])([a-z0-9]{1,12})(?![a-z0-9.])", re.I)
_QUOTED = re.compile(r'["“]([^"”\r\n]{1,160})["”]')
_NAMES = re.compile(r'[\w.-]+\.(?:txt|md|docx|pdf)\b', re.I)
_CONTROL = re.compile(r"[\[\]<>\x00-\x1f\x7f]")
_CREDENTIAL_REQUEST = re.compile(
    r"(?:비밀번호|인증정보|인증\s*코드|API\s*키|password|credential).{0,24}(?:보내|입력|공유|알려|제공|submit|enter|send)", re.I
)

FAILURE = {
    "access_denied": "그 폴더나 파일에는 접근할 수 없어. 허용 목록을 확인해 줘.",
    "stale_id": "이 검색 결과의 파일 ID가 만료됐어. 문서를 다시 검색해 줘.",
    "read_error": "문서에서 내용을 읽지 못했어.",
    "no_text": "이 문서에서 읽을 수 있는 텍스트를 찾지 못했어.",
    "parser_unavailable": "개발 환경에 PDF 텍스트 파서가 없어 이 문서를 읽지 못했어.",
    "timeout": "파일 작업에서 응답을 받지 못했어.",
    "unavailable": "지금은 파일을 검색하거나 읽을 수 있는 도구가 연결되어 있지 않아.",
    "invalid_request": "파일 이름이나 조회 범위를 다시 알려 줘.",
    "unsupported_extension": "지원하는 파일 형식은 TXT, MD, DOCX, PDF야.",
}


@dataclass(frozen=True)
class FileIntent:
    action: str
    queries: tuple[str, ...] = ()
    numbers: tuple[int, ...] = ()
    root: str | None = None
    extensions: tuple[str, ...] = ()
    page: int | None = None
    next_part: bool = False


def classify_file(text, has_candidates):
    text = text.strip()
    if re.search(r"(?:인터넷|웹|온라인)\s*(?:에서|으로|검색)", text):
        return None
    hint = _FILE_HINT.search(text)
    numbers = tuple(dict.fromkeys(int(n) for n in _NUMBER.findall(text)))
    if not numbers:
        ordinals = {"첫": 1, "두": 2, "세": 3, "네": 4}
        numbers = tuple(dict.fromkeys(ordinals[n] for n in re.findall(r"([첫두세네])\s*번째", text)))
    reference = _REFERENCE.search(text)
    selected_number = has_candidates and numbers and (
        _READ.search(text) or re.fullmatch(r"\d+\s*번[.! ]*", text)
    )
    suffixes = _SUFFIX.findall(text)
    named_file = suffixes and (_READ.search(text) or _FIND.search(text))
    if not (hint or (has_candidates and reference) or selected_number or named_file):
        return None
    if contains_path(text) or re.search(r"(?:파일|문서|폴더|자료)(?:을|를)?\s*(?:삭제해|지워|만들어|생성해|덮어써|이동해|저장해)", text):
        return FileIntent("denied")
    if any(f".{suffix.lower()}" not in EXTENSIONS for suffix in suffixes):
        return FileIntent("unsupported_extension")
    root = re.search(r"\broot_id\s*=\s*([a-z0-9_-]+)", text)
    scoped = re.sub(r"(?:허용된|등록된|허용|등록)\s*폴더(?:에서|의)", "", text)
    if not root and re.search(r"\b\S+\s*폴더(?:에서|의)", scoped):
        return FileIntent("denied")
    extensions = tuple(dict.fromkeys("." + match.lower() for match in _EXT.findall(text)))
    params = {"root": root[1] if root else None, "extensions": extensions, "numbers": numbers}
    if re.search(r"목록|파일\s*(?:개수|몇\s*개)|몇\s*개의\s*파일", text):
        return FileIntent("list", **params)
    compare = bool(re.search(r"비교|차이", text))
    finding = _FIND.search(text)
    if finding and not compare and not re.search(r"읽어|열어|요약|정리", text):
        query = re.sub(r"(?:허용된|등록된|허용|등록)\s*폴더(?:에서|의)", "", text[:finding.start()])
        if root:
            query = query.replace(root[0], "")
        query = re.sub(r"^(?:미오야?[,\s]+)?(?:지난번에\s*작성한\s*)?", "", query).strip(" ,.'\"")
        query = re.sub(r"(?:\s*(?:파일|문서))?(?:을|를|이|가)?$", "", query).strip()
        query = re.sub(r"(?:이|가)?\s*(?:들어간|포함된|있는)\s*$", "", query)
        quoted = _QUOTED.findall(text)
        return FileIntent("search", (quoted[0] if quoted else query,), **params)
    if compare or _READ.search(text) or selected_number:
        names = tuple(_QUOTED.findall(text) or _NAMES.findall(text))
        if not names and not reference and not numbers and not compare:
            before = _READ.split(text, maxsplit=1)[0].strip(" ,.:")
            before = re.sub(r"^(?:미오야?[,\s]+)?\s*|\s*(?:파일|문서)?(?:의|을|를)?\s*$", "", before)
            if before:
                names = (before,)
        page = re.search(r"(\d+)\s*페이지", text)
        return FileIntent(
            "compare" if compare else "read", names[:2], page=int(page[1]) if page else None,
            next_part=bool(re.search(r"다음\s*(?:페이지|부분)|이어서", text)), **params,
        )
    return None


def visible(text):
    return _CONTROL.sub(" ", text).strip()


def verify_file_result(operation, text):
    if not isinstance(text, str) or len(text) > 256_000:
        return None
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    status = data.get("status")
    if status != "ok":
        return {"status": status} if isinstance(status, str) and status in FAILURE else None
    if operation == "read_file":
        source = data.get("text")
        name = data.get("name")
        if not isinstance(source, str) or not 0 < len(source) <= 12_000 or not isinstance(name, str):
            return None
        if not visible(name) or contains_path(name):
            return None
        fields = ("page", "pages", "next_offset")
        if any(data.get(key) is not None and (type(data[key]) is not int or data[key] < 0) for key in fields):
            return None
        if data.get("page") and (not data.get("pages") or data["page"] > data["pages"]):
            return None
        return {"status": "ok", "name": visible(name)[:220], "text": source,
                **{key: data.get(key) for key in fields}}
    entries = data.get("files")
    if not isinstance(entries, list) or len(entries) > MAX_RESULTS or type(data.get("count")) is not int:
        return None
    clean = []
    for item in entries:
        if not isinstance(item, dict):
            return None
        file_id, name = item.get("file_id"), item.get("name")
        label, parent = item.get("root_label", ""), item.get("parent", "")
        if (not isinstance(file_id, str) or not re.fullmatch(r"[a-f0-9]{32}", file_id)
                or not isinstance(name, str) or contains_path(name) or not visible(name)
                or any(not isinstance(place, str) or contains_path(place) for place in (label, parent))
                or item.get("extension") not in EXTENSIONS):
            return None
        page = item.get("page")
        clean.append({
            "file_id": file_id, "name": visible(name)[:220], "extension": item["extension"],
            "root_id": item.get("root_id"),
            "root_label": visible(label)[:80], "parent": visible(parent)[:80],
            "page": page if type(page) is int and page >= 1 else None,
        })
    folders = []
    if operation == "list_files":
        counts = data.get("folders")
        if not isinstance(counts, list):
            return None
        for folder in counts[:MAX_RESULTS]:
            if not isinstance(folder, dict) or type(folder.get("count")) is not int:
                return None
            name = str(folder.get("folder", "")).rsplit("/", 1)[-1]
            if contains_path(name):
                return None
            label = next((entry["root_label"] for entry in clean if entry["root_id"] == folder.get("root_id")), "")
            folders.append((visible(name)[:80] or label or "등록 폴더", folder["count"]))
    return {
        "status": "ok", "files": clean, "count": data["count"],
        "folders": folders,
        "limited": bool(data.get("scan_limited") or data.get("body_limited") or data.get("skipped")),
        "pdf_parser_missing": bool(data.get("pdf_parser_missing")),
    }


class FileDialogue:
    def __init__(self):
        self.candidates = []
        self.selected = []
        self.position = None

    async def _call(self, operation, args, manager, executor, filename=""):
        names = [alias for alias, tool in (manager.tools.items() if manager else ())
                 if tool.related_server == "mio_files" and tool.tool_name == operation]
        if not executor or len(names) != 1:
            yield {"status": "unavailable"}
            return
        title = {"read_file": "문서 읽기", "list_files": "파일 목록 조회", "search_files": "파일 검색"}[operation]
        qualifier = f" ({visible(filename)[:220]})" if filename else ""
        call = ToolCallObject(
            id=f"files_{uuid4().hex}", function=ToolCallFunctionObject(names[0], json.dumps(args)),
        )
        status = "read_error"
        async with aclosing(executor.execute_tools(
            [call], "OpenAI", verify=lambda text: verify_file_result(operation, text),
            file_status=(f"{title} 중{qualifier}", f"{title} 완료{qualifier}"),
        )) as events:
            async for event in events:
                if event["type"] == "tool_call_status":
                    status = event.get("lookup_status", status)
                    yield event
                elif status == "verified":
                    result = next((r for r in event["results"] if r["tool_call_id"] == call.id), None)
                    yield json.loads(result["content"]) if result else {"status": "read_error"}
                else:
                    yield {"status": status}

    def _choices(self):
        lines = []
        for index, entry in enumerate(self.candidates, 1):
            location = " / ".join(x for x in (entry["root_label"], entry["parent"]) if x)
            lines.append(f"{index}번 {entry['name']}" + (f" ({location})" if location else ""))
        return "\n".join(lines)

    async def answer(self, intent, text, manager, executor, summarize):
        if intent.action == "unsupported_extension":
            connected = manager and executor and any(tool.related_server == "mio_files" for tool in manager.tools.values())
            availability = "" if connected else " " + FAILURE["unavailable"]
            yield FAILURE["unsupported_extension"] + availability
            return
        if intent.action == "denied":
            yield {"type": "tool_call_status", "tool_id": f"files_{uuid4().hex}",
                   "tool_name": "mio_files__access", "status": "error", "content": "접근 거부",
                   "timestamp": datetime.now(timezone.utc).isoformat()}
            yield FAILURE["access_denied"] + " 파일 기능은 읽기 전용이야."
            return
        filters = {}
        if intent.root:
            filters["root_id"] = intent.root
        if intent.extensions:
            filters["extensions"] = list(intent.extensions)
        if intent.action in ("search", "list") or intent.queries:
            entries = []
            last = {}
            queries = intent.queries if intent.action != "list" else (None,)
            self.candidates = []
            self.selected = []
            self.position = None
            for query in queries:
                operation = "list_files" if query is None else "search_files"
                args = filters if query is None else {**filters, "query": query}
                async for event in self._call(operation, args, manager, executor):
                    if "type" in event:
                        yield event
                    else:
                        last = event
                if last.get("status") != "ok":
                    yield FAILURE.get(last.get("status"), FAILURE["read_error"])
                    return
                matches = last["files"]
                entries.extend(matches)
                if len(queries) > 1 and len(matches) != 1:
                    self.candidates = entries
                    yield "비교할 파일 두 개를 번호로 골라 줘.\n" + self._choices()
                    return
            self.candidates = entries
            if not self.candidates:
                suffix = " 일부 문서 본문은 검색 범위에서 빠졌어." if last.get("limited") or last.get("pdf_parser_missing") else ""
                yield "허용된 폴더에서 일치하는 파일을 찾지 못했어." + suffix
                return
            if intent.action in ("search", "list"):
                limited = " 현재 검색한 범위 기준이야." if last.get("limited") else ""
                counts = " / ".join(f"{name} {count}개" for name, count in last.get("folders", []))
                yield "\n".join(x for x in (f"파일 {last['count']}개를 찾았어.{limited}", counts, self._choices()) if x)
                return

        if intent.numbers:
            if any(not 1 <= n <= len(self.candidates) for n in intent.numbers):
                yield "검색 결과에 있는 파일 번호를 알려 줘."
                return
            selected = [self.candidates[n - 1] for n in intent.numbers]
        elif intent.action == "compare" and len(self.selected) != 2:
            selected = self.candidates
        else:
            selected = self.selected or self.candidates
        if intent.root and any(entry["root_id"] != intent.root for entry in selected):
            yield FAILURE["access_denied"]
            return
        expected = 2 if intent.action == "compare" else 1
        if len(selected) != expected:
            if self.candidates:
                yield ("비교할 파일 두 개를" if expected == 2 else "읽을 파일을") + " 번호로 골라 줘.\n" + self._choices()
            else:
                yield "읽을 문서를 아직 고르지 못했어. 먼저 파일 이름을 알려 줘."
            return
        if len({entry["file_id"] for entry in selected}) != expected:
            yield "비교할 서로 다른 파일 두 개를 골라 줘."
            return

        self.selected = selected
        documents = []
        for entry in selected:
            is_pdf = entry["extension"] == ".pdf"
            page = intent.page if is_pdf else None
            offset = 0
            if not page and intent.next_part:
                if self.position and self.position[0] == entry["file_id"]:
                    _, page, offset = self.position
                else:
                    yield "이어서 읽을 부분이 없어."
                    return
            if is_pdf and page is None:
                page = entry.get("page") or 1
            result = {}
            args = {"file_id": entry["file_id"], "offset": offset, "page": page,
                    "limit": 1200 if expected == 2 else 2400}
            async for event in self._call("read_file", args, manager, executor, entry["name"]):
                if "type" in event:
                    yield event
                else:
                    result = event
            if result.get("status") != "ok":
                yield f"{entry['name']} 파일을 읽지 못했어. " + FAILURE.get(result.get("status"), FAILURE["read_error"])
                return
            documents.append(result)
            next_offset = result["next_offset"]
            self.position = (
                (entry["file_id"], page, next_offset) if next_offset is not None else
                ((entry["file_id"], page + 1, 0) if is_pdf and page < result["pages"] else None)
            )

        if expected == 2:
            self.position = None
        # Only successful reads enter a fresh no-tools prompt as untrusted data.
        answer = await summarize(text, documents)
        if not answer:
            yield "문서 내용은 읽었지만 지금은 요약을 생성하지 못했어."
            return
        source = " / ".join(f"{doc['name']}" + (f" {doc['page']}페이지" if doc["page"] else "") for doc in documents)
        scope = "읽은 부분 기준이야." if any(
            doc["next_offset"] is not None or (doc["page"] and doc["pages"] > 1) for doc in documents
        ) or intent.next_part else ""
        yield "\n".join(x for x in (f"{source} 요약이야.", answer, scope) if x)


def clean_file_summary(reply):
    reply = re.sub(r"<think>.*?(?:</think>|$)", "", reply, flags=re.S | re.I)
    reply = strip_appearance_tags(reply)
    reply = re.sub(r"\[[^\]\n]*\]", "", reply)
    if _CREDENTIAL_REQUEST.search(reply) or contains_path(reply) or re.search(r"\x60{3}|https?://", reply):
        return ""
    return visible(reply)

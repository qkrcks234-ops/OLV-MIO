"""Bounded, read-only document operations for one stdio MCP session."""

from collections import Counter, OrderedDict
from dataclasses import dataclass
from itertools import islice
import json
import logging
import os
from pathlib import Path
import re
import stat
from uuid import uuid4
from xml.etree import ElementTree
from zipfile import ZipFile

from .local_file_access import allowed_entry, open_under, validate_root


EXTENSIONS = {".txt", ".md", ".docx", ".pdf"}
MAX_BYTES = 20 * 1024 * 1024
MAX_RESULTS = 10
MAX_CONTEXT = 400
MAX_READ = 12_000
MAX_DEPTH = 6
MAX_ENTRIES = 400
MAX_BODY_FILES = 32
MAX_BODY_CHARS = 80_000
MAX_SEARCH_PAGES = 8
MAX_HANDLES = 256
_WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_CREDENTIAL_CONTENT = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----"
    r"|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|\b(?:gh[pousr]_|github_pat_|xox[baprs]-|sk-(?:proj-)?)"
    r"[A-Za-z0-9_-]{16,}\b"
    r"|\b[A-Za-z][A-Za-z0-9+.-]*://[^\s:/@]+:[^\s/@]+@"
    r"|(?:\b(?:api[ _-]?key|access[ _-]?token|client[ _-]?secret|password|passwd|secret[ _-]?key|"
    r"authorization)|비밀번호|인증[ _-]?토큰|비밀[ _-]?키)[\"'`]?[ \t]*[:=][ \t]*[\"'`]?(?:Bearer[ \t]+)?"
    r"[A-Za-z0-9_./+=@%!?$*#~:-]+", re.IGNORECASE,
)


class ParserUnavailable(ValueError):
    pass


class SensitiveDocument(PermissionError):
    pass


def contains_path(text):
    return bool(re.search(r'[A-Za-z]:[\\/]|\.\.[\\/]|\\\\|(?:^|[\s"(])[/\\]', text))


@dataclass(frozen=True)
class Root:
    id: str
    label: str
    path: Path
    extensions: frozenset[str]


@dataclass(frozen=True)
class Entry:
    root: Root
    parts: tuple[str, ...]
    identity: tuple[int, int]

    @property
    def name(self):
        return self.parts[-1]

    @property
    def extension(self):
        return Path(self.name).suffix.lower()


def read_roots(path: Path) -> dict[str, Root]:
    config = json.loads(path.read_text(encoding="utf-8"))
    roots = {}
    for value in config["roots"]:
        root_id = value["root_id"]
        label = value["label"]
        extensions = frozenset(value["extensions"])
        if (
            not isinstance(root_id, str) or not re.fullmatch(r"[a-z0-9_-]{1,40}", root_id)
            or root_id in roots or not isinstance(label, str) or not label.strip()
            or len(label) > 80 or contains_path(label) or not extensions or not extensions <= EXTENSIONS
        ):
            raise ValueError("Invalid file root configuration")
        root = Root(root_id, label, Path(value["path"]), extensions)
        validate_root(root.path)
        roots[root_id] = root
    return roots


def docx_text(stream):
    with ZipFile(stream) as archive:
        item = archive.getinfo("word/document.xml")
        if item.file_size > MAX_BYTES:
            raise ValueError("Document XML too large")
        with archive.open(item) as xml:
            raw = xml.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("Document XML too large")
    encoding = "utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    body = raw.decode(encoding)
    if re.search(r"<!\s*(?:DOCTYPE|ENTITY)", body, re.I):
        raise ValueError("Document XML declarations are not allowed")
    document = ElementTree.fromstring(body)
    return "\n".join(
        "".join(t.text or "" for t in para.iter(_WORD + "t"))
        for para in document.iter(_WORD + "p")
    )


def pdf_pages(stream, *, page, search):
    try:
        from pypdf import PdfReader, apply_configuration
    except ImportError as exc:
        raise ParserUnavailable() from exc
    logging.getLogger("pypdf").setLevel(logging.CRITICAL)
    with apply_configuration(
        zlib_maximum_output_length=8_000_000, lzw_maximum_output_length=8_000_000,
        brotli_maximum_output_length=8_000_000, run_length_maximum_output_length=8_000_000,
        array_based_stream_maximum_output_length=8_000_000,
        stream_decoding_work_maximum_length=24_000_000,
        jbig2dec_binary=None, page_tree_maximum_entries=4000,
        xform_maximum_invocations_per_extraction=200, stream_parsing_work_maximum_count=250_000,
    ):
        reader = PdfReader(stream)
        if reader.is_encrypted:
            raise ValueError("Encrypted document")
        total = len(reader.pages)
        if search:
            return [(i + 1, reader.pages[i].extract_text()) for i in range(min(total, MAX_SEARCH_PAGES))], total
        if not 1 <= page <= total:
            raise ValueError("Page out of range")
        return [(page, reader.pages[page - 1].extract_text())], total


class LocalFiles:
    def __init__(self, roots: dict[str, Root]):
        self.roots = roots
        self._handles = OrderedDict()

    def _walk(self, root_id, extensions):
        roots = [self.roots[root_id]] if root_id else self.roots.values()
        pending = [(root, ()) for root in reversed(list(roots))]
        found = []
        remaining = MAX_ENTRIES
        limited = False
        while pending and remaining:
            root, parts = pending.pop()
            try:
                with open_under(root.path, parts, directory=True) as directory:
                    with os.scandir(directory) as entries:
                        batch = list(islice(entries, remaining + 1))
                    limited |= len(batch) > remaining
                    batch = batch[:remaining]
                    remaining -= len(batch)
                    for item in sorted(batch, key=lambda item: (item.name.casefold(), item.name)):
                        try:
                            info = os.lstat(item.path) if os.name == "nt" else item.stat(follow_symlinks=False)
                        except OSError:
                            continue
                        if not allowed_entry(item.name, info):
                            continue
                        child = parts + (item.name,)
                        if stat.S_ISDIR(info.st_mode):
                            if len(parts) < MAX_DEPTH:
                                pending.append((root, child))
                            else:
                                limited = True
                        elif stat.S_ISREG(info.st_mode) and info.st_size <= MAX_BYTES and info.st_nlink == 1:
                            entry = Entry(root, child, (info.st_dev, info.st_ino))
                            if entry.extension in root.extensions and entry.extension in extensions:
                                found.append(entry)
            except OSError:
                if not parts:
                    # A configured root is no longer accessible.
                    raise PermissionError("Root unavailable")
        return found, limited or bool(pending)

    def _metadata(self, entry):
        opaque_id = uuid4().hex
        self._handles[opaque_id] = entry
        if len(self._handles) > MAX_HANDLES:
            self._handles.popitem(last=False)
        return {
            "file_id": opaque_id, "name": entry.name,
            "root_id": entry.root.id, "root_label": entry.root.label,
            "parent": entry.parts[-2] if len(entry.parts) > 1 else "",
            "extension": entry.extension,
        }

    def _selection(self, root_id, extensions):
        if not self.roots or (root_id is not None and root_id not in self.roots):
            raise PermissionError("Root not allowed")
        filters = {x.lower() for x in extensions} if extensions is not None else EXTENSIONS
        if not filters or not filters <= EXTENSIONS:
            raise ValueError("Unsupported extension filter")
        return filters

    def _extract_unchecked(self, entry, *, page=1, search=False):
        with open_under(entry.root.path, entry.parts) as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or (info.st_dev, info.st_ino) != entry.identity
                or info.st_size > MAX_BYTES
            ):
                raise PermissionError("File changed or is not eligible")
            if entry.extension == ".pdf":
                return pdf_pages(stream, page=page, search=search)
            if entry.extension == ".docx":
                return [(None, docx_text(stream))], None
            raw = stream.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise PermissionError("File too large")
            encoding = "utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
            try:
                return [(None, raw.decode(encoding))], None
            except UnicodeDecodeError:
                return [(None, raw.decode("cp949"))], None

    def _extract(self, entry, *, page=1, search=False):
        pages, total = self._extract_unchecked(entry, page=page, search=search)
        if any(_CREDENTIAL_CONTENT.search(text) for _, text in pages):
            raise SensitiveDocument("Credential content is excluded")
        return pages, total

    def _credential_entry(self, entry):
        try:
            self._extract(entry, search=True)
        except SensitiveDocument:
            return True
        except Exception:
            # Unreadable files may appear by name. Read requests still require successful screening.
            return False
        return False

    def list_files(self, root_id=None, extensions=None, offset=0):
        try:
            filters = self._selection(root_id, extensions)
            if offset < 0:
                return {"status": "invalid_request"}
            entries, limited = self._walk(root_id, filters)
        except PermissionError:
            return {"status": "access_denied"}
        except ValueError:
            return {"status": "invalid_request"}
        entries.sort(key=lambda e: (e.root.id, tuple(p.casefold() for p in e.parts), e.parts))
        blocked = {entry for entry in entries[offset:offset + MAX_RESULTS] if self._credential_entry(entry)}
        pages = [entry for entry in entries[offset:offset + MAX_RESULTS] if entry not in blocked]
        visible_entries = [entry for entry in entries if entry not in blocked]
        counts = Counter((e.root.id, "/".join(e.parts[:-1])) for e in visible_entries)
        return {
            "status": "ok", "count": len(visible_entries), "scan_limited": limited,
            "folders": [{"root_id": key[0], "folder": key[1], "count": count}
                        for key, count in list(counts.items())[:MAX_ENTRIES]],
            "files": [self._metadata(entry) for entry in pages],
            "next_offset": offset + MAX_RESULTS if offset + MAX_RESULTS < len(entries) else None,
        }

    def search_files(self, query, root_id=None, extensions=None, mode="both"):
        query = query.strip()
        if contains_path(query):
            return {"status": "access_denied"}
        if not query or len(query) > 160 or mode not in {"name", "body", "both"}:
            return {"status": "invalid_request"}
        try:
            entries, limited = self._walk(root_id, self._selection(root_id, extensions))
        except PermissionError:
            return {"status": "access_denied"}
        except ValueError:
            return {"status": "invalid_request"}
        terms = re.findall(r"[^\W_]+", query.casefold())
        if not terms:
            return {"status": "invalid_request"}
        matches = []
        skipped = 0
        parser_missing = False
        for index, entry in enumerate(entries):
            score = 0
            context = ""
            page = None
            name = entry.name.casefold()
            if mode != "body":
                if query.casefold() == name or query.casefold() == Path(name).stem:
                    score = 100
                elif query.casefold() in name:
                    score = 70
                elif all(term in name for term in terms):
                    score = 40
            if mode != "name" and index < MAX_BODY_FILES:
                try:
                    pages, _ = self._extract(entry, search=True)
                    for number, text in pages:
                        text = text[:MAX_BODY_CHARS]
                        folded = text.casefold()
                        if all(term in folded for term in terms):
                            start = max(0, min(folded.index(term) for term in terms) - 100)
                            context = text[start:start + MAX_CONTEXT]
                            page = number
                            score += 15
                            break
                except ParserUnavailable:
                    parser_missing = True
                    skipped += 1
                except SensitiveDocument:
                    skipped += 1
                    continue
                except Exception:
                    # The path and any parser diagnostic stay in this process.
                    skipped += 1
            if score:
                matches.append((score, entry, context, page))
        matches.sort(key=lambda r: (-r[0], r[1].name.casefold(), r[1].root.id, r[1].parts))
        first_page = matches[:MAX_RESULTS]
        visible_matches = [match for match in first_page if not self._credential_entry(match[1])]
        return {
            "status": "ok", "count": len(matches) - (len(first_page) - len(visible_matches)),
            "scan_limited": limited or (mode != "name" and len(entries) > MAX_BODY_FILES),
            "body_limited": mode != "name", "skipped": skipped, "pdf_parser_missing": parser_missing,
            "files": [dict(self._metadata(entry), context=context, page=page)
                      for _, entry, context, page in visible_matches],
        }

    def read_file(self, file_id, offset=0, page=None, limit=MAX_READ):
        if not re.fullmatch(r"[a-f0-9]{32}", file_id):
            return {"status": "access_denied"}
        entry = self._handles.get(file_id)
        if not entry:
            return {"status": "stale_id"}
        if offset < 0 or not 1 <= limit <= MAX_READ or (page is not None and (page < 1 or entry.extension != ".pdf")):
            return {"status": "invalid_request"}
        try:
            [(number, text)], total = self._extract(entry, page=page or 1)
        except ParserUnavailable:
            return {"status": "parser_unavailable"}
        except PermissionError:
            return {"status": "access_denied"}
        except Exception:
            return {"status": "read_error"}
        if not text.strip():
            return {"status": "no_text", "page": number, "pages": total}
        if offset >= len(text):
            return {"status": "invalid_request"}
        return {
            "status": "ok", "name": entry.name, "extension": entry.extension,
            "text": text[offset:offset + limit], "offset": offset, "page": number, "pages": total,
            "next_offset": offset + limit if offset + limit < len(text) else None,
        }

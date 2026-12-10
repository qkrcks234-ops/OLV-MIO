"""Development-only model selection for the shared Ollama provider."""

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from loguru import logger


GEMMA = "gemma4:12b"
QWEN = "qwen3.5:4b-q4_K_M"
# OpenAI-compatible requests use this local Modelfile, sharing the installed weights.
QWEN_RUNTIME = "mio-qwen35:4b-q4_k_m-ctx8192"
QWEN_CONTEXT = 8192


@dataclass(frozen=True)
class ModelProfile:
    label: str
    runtime: str
    reasoning_effort: str | None = None
    context_length: int | None = None


PROFILES = {
    GEMMA.lower(): ModelProfile("Gemma 4 12B — 고성능", GEMMA, "none"),
    QWEN.lower(): ModelProfile("Qwen3.5 4B — 경량", QWEN_RUNTIME, "none", QWEN_CONTEXT),
}


def model_profile(model):
    return PROFILES.get(model.lower(), ModelProfile(model, model))


def runtime_name(model):
    return model_profile(model).runtime.lower()


class OllamaModels:
    def __init__(self, provider, config_path: Path):
        self.provider = provider
        self.base_temperature = provider.temperature
        url = urlsplit(provider.base_url)
        if url.scheme != "http" or url.hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("Development model switching requires local Ollama")
        self.base_url = f"{url.scheme}://{url.netloc}"
        self.config_path = config_path
        self.selected = provider.model
        self.models = {}
        self.metadata = {}
        self.catalog_error = None
        self.running_error = None
        self.checked_at = float("-inf")
        self.loaded = {}
        self.phase = "loading"
        self.error = None
        self.target = self.selected
        self.ready = False
        self.owned = None
        self.task = None
        self.admission = asyncio.Lock()

    async def _api(self, path, payload=None, timeout=8):
        async with httpx.AsyncClient(base_url=self.base_url, trust_env=False, timeout=timeout) as client:
            response = await (client.get(path) if payload is None else client.post(path, json=payload))
            response.raise_for_status()
            data = response.json()
            if data.get("error"):
                raise ValueError("Ollama rejected the model operation")
            return data

    async def _catalog(self):
        data = await self._api("/api/tags")
        tags = {m["name"].lower(): m for m in data["models"]}
        visible_tags = {key: tag for key, tag in tags.items()
                        if key != QWEN_RUNTIME and not key.endswith(":cloud")
                        and not tag.get("remote_host") and not tag.get("remote_model")}
        metadata = {}
        models = {}
        discovery_limit = asyncio.Semaphore(4)

        async def describe(key, tag):
            fingerprint = (tag.get("digest"), tag.get("modified_at"))
            cached = self.metadata.get(key)
            if cached and cached[0] == fingerprint:
                return key, fingerprint, cached[1]
            async with discovery_limit:
                return key, fingerprint, await self._api("/api/show", {"model": tag["name"]})

        for key, fingerprint, info in await asyncio.gather(*(
            describe(key, tag) for key, tag in visible_tags.items()
        )):
            metadata[key] = fingerprint, info
            capabilities = info.get("capabilities")
            if not isinstance(capabilities, list):
                raise ValueError("Ollama 모델의 지원 기능을 확인할 수 없어요.")
            if "completion" not in capabilities or info.get("remote_host") or info.get("remote_model"):
                continue
            name = tags[key]["name"]
            profile = model_profile(name)
            context_length = profile.context_length
            for line in info.get("parameters", "").splitlines():
                fields = line.split()
                if context_length is None and len(fields) == 2 and fields[0] == "num_ctx" and fields[1].isdigit():
                    context_length = int(fields[1])
            models[key] = {
                "id": name, "label": profile.label, "installed": True,
                "thinking": "disabled" if profile.reasoning_effort == "none" else
                ("default" if "thinking" in capabilities else "unsupported"),
                "tools": "tools" in capabilities, "vision": "vision" in capabilities,
                "configuredContextLength": context_length,
                "available": key != QWEN.lower() or QWEN_RUNTIME in tags,
            }
        self.models, self.metadata = models, metadata
        self.catalog_error = None

    async def _running(self):
        data = await self._api("/api/ps")
        self.loaded = {m["name"].lower(): m for m in data["models"]}
        self.running_error = None
        return self.loaded

    async def _unload(self, name):
        if name not in await self._running():
            return
        await self._api("/api/generate", {"model": name, "stream": False, "keep_alive": 0}, 30)
        for _ in range(80):
            if name not in await self._running():
                return
            await asyncio.sleep(0.25)
        raise TimeoutError("이전 모델의 언로드를 확인하지 못했어요.")

    async def _prepare_qwen(self):
        model = await self._api("/api/show", {"model": QWEN_RUNTIME})
        if not any(line.split() == ["num_ctx", str(QWEN_CONTEXT)]
                   for line in model.get("parameters", "").splitlines()):
            raise ValueError("Qwen 개발용 모델의 8192 컨텍스트 설정을 확인하지 못했어요.")

    async def _load(self, model):
        name = runtime_name(model)
        peers = {GEMMA, QWEN.lower(), QWEN_RUNTIME, self.owned} - {name}
        if peers.intersection(await self._running()):
            raise ValueError("다른 클라이언트에서 같은 전환 대상 모델을 사용 중이에요.")
        self.owned = name
        await self._api("/api/generate", {
            "model": model_profile(model).runtime, "stream": False, "keep_alive": self.provider.keep_alive,
        }, 180)
        row = (await self._running()).get(name)
        if not row or peers.intersection(self.loaded):
            raise ValueError("Ollama에서 모델이 단독으로 로드됐는지 확인하지 못했어요.")
        if model_profile(model).context_length and row.get("context_length") != model_profile(model).context_length:
            raise ValueError("실제 Qwen 컨텍스트가 8192가 아니에요.")

    def _activate(self, model):
        info = self.models[model.lower()]
        profile = model_profile(model)
        self.provider.support_tools = info["tools"]
        self.provider.accepts_images = info["vision"]
        self.provider.temperature = self.base_temperature if model.lower() in PROFILES else None
        self.provider.extra_body = {"reasoning_effort": profile.reasoning_effort} if profile.reasoning_effort else None
        self.provider.model = profile.runtime
        self.selected = model
        self.ready = True

    def _save(self, model):
        pending = self.config_path.with_suffix(".tmp")
        try:
            pending.write_text(json.dumps({"model": model}) + "\n", encoding="utf-8")
            pending.replace(self.config_path)
        finally:
            pending.unlink(missing_ok=True)

    async def initialize(self):
        try:
            saved = json.loads(self.config_path.read_text(encoding="utf-8")).get("model")
        except (OSError, ValueError, AttributeError):
            saved = None
        if isinstance(saved, str) and saved.strip():
            self.selected = saved
        await self._change(self.selected, None, persist=False)

    async def refresh(self, force=False):
        async with self.admission:
            now = asyncio.get_running_loop().time()
            if self.phase == "loading" or (not force and now - self.checked_at < 3):
                return
            self.checked_at = now
            try:
                await self._catalog()
            except (httpx.HTTPError, ValueError, KeyError, TypeError):
                self.catalog_error = "Ollama 설치 목록을 갱신하지 못했어요. 마지막 확인 목록을 표시해요."
            try:
                await self._running()
            except (httpx.HTTPError, ValueError, KeyError, TypeError):
                self.running_error = "Ollama의 현재 실행 모델을 확인하지 못했어요."

    def selection_missing(self):
        return self.catalog_error is None and self.selected.lower() not in self.models

    def conversation_ready(self):
        profile = self.models.get(self.selected.lower())
        return self.phase != "loading" and self.ready and bool(profile and profile["available"])

    async def status(self):
        active = self.loaded.get(runtime_name(self.selected), {})
        missing = self.selection_missing()
        catalog = sorted(self.models.values(), key=lambda model: model["id"].lower())
        return {
            "schemaVersion": 2,
            "selected": self.selected, "target": self.target, "phase": self.phase,
            "ready": self.conversation_ready(), "error": self.error,
            "contextLength": active.get("context_length"),
            "resident": bool(active) if not self.running_error else None,
            "catalogError": self.catalog_error, "runningError": self.running_error,
            "selectionMissing": missing,
            "runningModels": [
                {"id": self.models.get(key, {}).get("id", row["name"]) if key != QWEN_RUNTIME else QWEN,
                 "runtime": row["name"], "contextLength": row.get("context_length")}
                for key, row in self.loaded.items()
            ],
            "models": catalog,
        }

    async def request(self, model, handler):
        await self.refresh()
        async with self.admission:
            if self.phase == "loading":
                return
            if self.catalog_error:
                raise ValueError(self.catalog_error)
            entry = self.models.get(model.lower())
            if not entry:
                raise ValueError("설치된 로컬 대화 모델을 선택해 주세요.")
            if not entry["available"]:
                raise ValueError("Qwen 개발용 8192 태그가 설치되어 있어야 해요.")
            if self.ready and entry["id"] == self.selected and self.phase != "error":
                return
            model = entry["id"]
            self.phase, self.target, self.error = "loading", model, None
            self.task = asyncio.create_task(self._change(model, handler))

    async def _change(self, model, handler, persist=True):
        previous = self.selected
        previous_ready = self.ready
        attempted_load = False
        try:
            if handler:
                await handler.publish_llm_models()
                # Existing turns include synthesis and the frontend playback acknowledgement.
                await asyncio.gather(*(
                    task for task in handler.current_conversation_tasks.values() if task
                ), return_exceptions=True)
            try:
                await self._catalog()
            except (httpx.HTTPError, ValueError, KeyError, TypeError):
                self.catalog_error = "Ollama 설치 목록을 갱신하지 못했어요. 마지막 확인 목록을 표시해요."
                raise
            entry = self.models.get(model.lower())
            if not entry:
                raise ValueError("선택한 로컬 대화 모델이 설치되어 있지 않아요.")
            if not entry["available"]:
                raise ValueError("Qwen 개발용 8192 태그가 설치되어 있어야 해요.")
            model = entry["id"]
            if model.lower() == QWEN.lower():
                await self._prepare_qwen()
            if self.owned and self.owned != runtime_name(model):
                await self._unload(self.owned)
                self.ready = False
            attempted_load = True
            await self._load(model)
            if persist:
                self._save(model)
            self._activate(model)
            self.phase = "ready"
        except (httpx.HTTPError, ValueError, KeyError, TypeError, OSError) as error:
            logger.warning("Development Ollama switch failed for {} ({})", model, type(error).__name__)
            self.error = str(error) if isinstance(error, (ValueError, TimeoutError)) else "Ollama 모델 로딩에 실패했어요."
            if model != previous and (attempted_load or not previous_ready):
                self.ready = False
                try:
                    failed = runtime_name(model)
                    if attempted_load and self.owned == failed:
                        await self._unload(failed)
                    if previous.lower() not in self.models:
                        raise ValueError("Previous model is unavailable")
                    if previous.lower() == QWEN.lower():
                        await self._prepare_qwen()
                    await self._load(previous)
                    self._activate(previous)
                except (httpx.HTTPError, ValueError, KeyError, TypeError, OSError):
                    logger.warning("Previous Ollama model {} could not be restored", previous)
            elif attempted_load:
                self.ready = False
            self.error += " 이전 모델을 사용할 수 있어요." if self.ready else " 모델을 다시 선택해 주세요."
            self.phase = "error"
        finally:
            self.target = None
            if handler:
                await handler.publish_llm_models()

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from src.open_llm_vtuber.agent.ollama_models import GEMMA, QWEN, QWEN_RUNTIME, OllamaModels


class ModelSwitchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.settings = Path(directory.name) / "selection.json"
        self.provider = SimpleNamespace(base_url="http://127.0.0.1:11434/v1",
                                        model=GEMMA, support_tools=True, keep_alive=300, temperature=0.5)
        self.running = {"unrelated:latest", GEMMA}
        self.catalog = {QWEN, QWEN_RUNTIME, GEMMA}
        self.capabilities = {}
        self.tags_error = False
        self.ops = []
        self.qwen_context = 8192
        self.models = OllamaModels(self.provider, self.settings)
        self.models._api = self.ollama
        self.models.owned = GEMMA
        self.models.phase = "ready"
        self.models.ready = True
        self.handler = SimpleNamespace(current_conversation_tasks={}, publish_llm_models=AsyncMock())

    async def ollama(self, path, payload=None, timeout=8):
        self.ops.append((path, payload))
        if path == "/api/tags":
            if self.tags_error:
                raise ValueError("offline")
            return {"models": [{"name": model} for model in self.catalog]}
        if path == "/api/ps":
            return {"models": [{"name": model, "context_length": self.qwen_context}
                               for model in self.running]}
        if path == "/api/show":
            name = payload["model"]
            return {"capabilities": self.capabilities.get(name, ["completion", "tools", "vision", "thinking"]),
                    "parameters": "num_ctx 8192" if name == QWEN_RUNTIME else ""}
        if path == "/api/generate" and payload["keep_alive"] == 0:
            self.running.remove(payload["model"])
        else:
            self.assertFalse(self.running.intersection({GEMMA, QWEN_RUNTIME}) - {payload["model"]})
            self.running.add(payload["model"])
        return {"done": True}

    async def test_wait_for_playback_and_switch_once(self):
        finish = asyncio.Event()
        turn = asyncio.create_task(finish.wait())
        self.addAsyncCleanup(self.cancel_turn, turn)
        self.handler.current_conversation_tasks["client"] = turn
        await self.models.request(QWEN, self.handler)
        await asyncio.sleep(0)
        self.assertEqual(self.models.phase, "loading")
        self.assertFalse(any(path == "/api/generate" for path, _ in self.ops))
        running_switch = self.models.task
        await self.models.request(QWEN, self.handler)
        self.assertIs(self.models.task, running_switch)
        finish.set()
        await running_switch
        self.assertEqual(self.provider.model, QWEN_RUNTIME)
        self.assertEqual(self.provider.temperature, 0.5)
        self.assertEqual(self.running, {"unrelated:latest", QWEN_RUNTIME})
        self.assertEqual(json.loads(self.settings.read_text())["model"], QWEN)
        self.assertEqual((await self.models.status())["contextLength"], 8192)

    async def cancel_turn(self, turn):
        turn.cancel()
        await asyncio.gather(turn, return_exceptions=True)

    async def test_wrong_effective_context_rolls_back_without_saving(self):
        self.qwen_context = 4096
        await self.models.request(QWEN, self.handler)
        await self.models.task
        self.assertEqual(self.provider.model, GEMMA)
        self.assertEqual(self.running, {"unrelated:latest", GEMMA})
        self.assertEqual(self.models.phase, "error")
        self.assertTrue(self.models.ready)
        self.assertFalse(self.settings.exists())

    async def test_missing_model_does_not_unload_active_model(self):
        self.catalog.remove(QWEN)
        with self.assertRaises(ValueError):
            await self.models.request(QWEN, self.handler)
        self.assertFalse(any(path == "/api/generate" for path, _ in self.ops))
        self.assertTrue(self.models.ready)

    async def test_catalog_discovery_removal_and_failure_are_distinct(self):
        self.catalog.update({"embed:latest", "new:latest", "remote:cloud"})
        self.capabilities["embed:latest"] = ["embedding"]
        self.capabilities["new:latest"] = ["completion"]
        await self.models.refresh(force=True)
        status = await self.models.status()
        self.assertEqual({m["id"] for m in status["models"]}, {GEMMA, QWEN, "new:latest"})
        self.tags_error = True
        await self.models.refresh(force=True)
        failed = await self.models.status()
        self.assertEqual(failed["models"], status["models"])
        self.assertFalse(failed["selectionMissing"])
        self.assertTrue(failed["catalogError"])
        self.tags_error = False
        self.catalog.remove(GEMMA)
        await self.models.refresh(force=True)
        self.assertTrue((await self.models.status())["selectionMissing"])
        self.assertFalse(self.models.conversation_ready())
        await self.models.request("new:latest", self.handler)
        await self.models.task
        self.assertEqual(self.provider.model, "new:latest")
        self.assertIsNone(self.provider.extra_body)
        self.assertIsNone(self.provider.temperature)
        self.assertFalse(self.provider.support_tools)
        self.assertFalse(self.provider.accepts_images)
        self.assertEqual(self.running, {"unrelated:latest", "new:latest"})

    async def test_empty_list_and_missing_qwen_profile_never_pull(self):
        self.catalog.discard(QWEN_RUNTIME)
        await self.models.refresh(force=True)
        qwen = next(m for m in (await self.models.status())["models"] if m["id"] == QWEN)
        self.assertFalse(qwen["available"])
        with self.assertRaisesRegex(ValueError, "8192"):
            await self.models.request(QWEN, self.handler)
        self.catalog.clear()
        await self.models.refresh(force=True)
        empty = await self.models.status()
        self.assertEqual(empty["models"], [])
        self.assertIsNone(empty["catalogError"])
        self.assertFalse(any(path in {"/api/pull", "/api/create", "/api/delete"} for path, _ in self.ops))

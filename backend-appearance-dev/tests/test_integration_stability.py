import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import test_appearance
from src.open_llm_vtuber.agent.output_types import DisplayText
from src.open_llm_vtuber.conversations.conversation_utils import finalize_conversation_turn
from src.open_llm_vtuber.conversations.tts_manager import TTSTaskManager
from src.open_llm_vtuber.message_handler import message_handler
from src.open_llm_vtuber.tts.tts_interface import TTSInterface


class MixedLookupTests(unittest.IsolatedAsyncioTestCase):
    make_context = test_appearance.AppearancePipelineTests.make_context
    feedback_turn = test_appearance.AppearancePipelineTests.feedback_turn

    async def test_combined_web_quote_keeps_validated_sources_and_applies_outfit(self):
        context = self.make_context(["[appearance:set:outfit.pajama_hood_up]"])
        agent = context.agent_engine

        async def lookup(intent):
            self.assertEqual(intent.query, "Godot 공식 문서")
            yield {"type": "web_reply", "text": "공식 문서에서 확인했어. [1]", "speech": "공식 문서에서 확인했어."}

        with patch.object(agent, "_web_turn", lookup):
            reply, packets, _ = await self.feedback_turn(
                context, [("applied", ["yf"])], "웹에서 Godot 공식 문서 찾아줘, 그리고 파자마 입어 줘.",
            )
        self.assertEqual([p["requested_action"] for p in packets if p["type"] == "appearance"],
                         ["set:outfit.pajama_hood_up"])
        self.assertIn("[1]", reply)
        self.assertIn("외형도 적용됐어", reply)
        self.assertNotIn("[1]", context.tts_engine.async_generate_audio.await_args.kwargs["text"])

    async def test_combined_file_search_keeps_result_when_model_is_unready(self):
        context = self.make_context(["[appearance:set:pose.arms_crossed]"])
        agent = context.agent_engine

        async def files(intent, question, *_):
            self.assertEqual(intent.queries, ("기획서",))
            yield "파일 1개를 찾았어.\n1번 기획서.md"

        with patch.object(agent._files, "answer", files):
            reply, packets, _ = await self.feedback_turn(
                context, [("model_not_ready", [])], "기획서 파일 찾아주고 팔짱을 껴 줘.",
            )
        self.assertEqual([p["requested_action"] for p in packets if p["type"] == "appearance"],
                         ["set:pose.arms_crossed"])
        self.assertIn("기획서.md", reply)
        self.assertIn("외형 변경은 확인하지 못했어", reply)


class PlaybackTests(unittest.IsolatedAsyncioTestCase):
    async def test_interrupted_thread_synthesis_cleans_late_cache_file(self):
        started, release, completed, removed = (Event() for _ in range(4))
        self.addCleanup(release.set)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "late.wav"

            class BlockingVoice(TTSInterface):
                def generate_audio(self, text, file_name_no_ext=None):
                    started.set()
                    release.wait(2)
                    path.write_bytes(b"RIFF")
                    completed.set()
                    return str(path)

                def remove_file(self, filepath, verbose=True):
                    super().remove_file(filepath, verbose)
                    removed.set()

            task = asyncio.create_task(BlockingVoice().async_generate_audio("테스트"))
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 1))
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            finally:
                release.set()
            self.assertTrue(await asyncio.to_thread(completed.wait, 1))
            self.assertTrue(await asyncio.to_thread(removed.wait, 1))
            self.assertFalse(path.exists())

    async def test_failed_synthesis_sends_text_before_completion_and_accepts_immediate_ack(self):
        manager = TTSTaskManager()
        self.addCleanup(manager.clear)
        self.addCleanup(message_handler.cleanup_client, "failed-audio")
        voice = SimpleNamespace(async_generate_audio=AsyncMock(side_effect=RuntimeError("test synthesis failure")))
        packets = []

        async def send(raw):
            packet = json.loads(raw)
            packets.append(packet)
            if packet["type"] == "backend-synth-complete":
                message_handler.handle_message("failed-audio", {"type": "frontend-playback-complete"})

        await manager.speak("테스트", DisplayText(text="테스트"), None, None, voice, send)
        await asyncio.wait_for(finalize_conversation_turn(manager, send, "failed-audio"), 1)
        self.assertEqual([p["type"] for p in packets],
                         ["audio", "backend-synth-complete", "force-new-message", "control"])
        self.assertIsNone(packets[0].get("audio"))
        self.assertEqual(packets[0]["display_text"]["text"], "테스트")


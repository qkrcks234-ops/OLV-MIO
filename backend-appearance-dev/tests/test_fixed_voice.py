import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from src.open_llm_vtuber.agent.output_types import DisplayText
from src.open_llm_vtuber.conversations import fixed_voice
from src.open_llm_vtuber.tts import local_voice_identity
from src.open_llm_vtuber.tts.gpt_sovits_tts import TTSEngine


class CueTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cache = fixed_voice.FixedVoiceCache()
        self.engine = TTSEngine()
        self.synth = AsyncMock(return_value={"audio": "wav", "volumes": [0, 1], "slice_length": 20})
        identity_patch = patch.object(fixed_voice, "local_voice_key", return_value="voice")
        self.identity = identity_patch.start()
        self.addCleanup(identity_patch.stop)

    async def request(self, speaker="MIO"):
        display = DisplayText("잠깐만.", speaker, "avatar")
        return await self.cache.payload(display, self.engine, self.synth)

    async def test_reuse_only_audio_across_turns(self):
        first = await self.request()
        first["turn_id"] = "first"
        first["playback_appearance"] = ["first-action"]
        first["volumes"].clear()
        second = await self.request("second speaker")
        self.synth.assert_awaited_once_with("잠깐만.", None, None, self.engine)
        self.assertEqual(second["volumes"], [0, 1])
        self.assertEqual((second["audio"], second["slice_length"]), ("wav", 20))
        self.assertEqual(second["display_text"]["name"], "second speaker")
        self.assertNotIn("turn_id", second)
        self.assertNotIn("playback_appearance", second)
        self.identity.return_value = "changed voice"
        await self.request()
        self.assertEqual(self.synth.await_count, 2)

    async def test_concurrent_requests_and_interrupted_waiter(self):
        entered, release = asyncio.Event(), asyncio.Event()

        async def delayed(*args):
            entered.set()
            await release.wait()
            return self.synth.return_value

        self.synth.side_effect = delayed
        first = asyncio.create_task(self.request())
        await entered.wait()
        others = [asyncio.create_task(self.request()) for _ in range(8)]
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await first
        release.set()
        packets = await asyncio.gather(*others)
        self.assertEqual(len({id(p) for p in packets}), 8)
        self.assertTrue(all(p["audio"] == "wav" for p in packets))
        self.synth.assert_awaited_once()

    async def test_silent_failure_and_exception_can_retry(self):
        self.synth.side_effect = [{"audio": None}, RuntimeError("failed"), self.synth.return_value]
        self.assertIsNone((await self.request())["audio"])
        with self.assertRaises(RuntimeError):
            await self.request()
        self.assertEqual((await self.request())["audio"], "wav")
        await self.request()
        self.assertEqual(self.synth.await_count, 3)

    async def test_unidentified_or_changing_model_does_not_seed_cache(self):
        self.identity.side_effect = ["old", "new", None, None]
        for _ in range(3):
            await self.request()
        self.assertEqual(self.synth.await_count, 3)
        self.assertIsNone(self.cache.voice)


class VoiceIdentityTests(unittest.TestCase):
    def test_key_covers_actual_request_options_weights_and_reference(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = root / "active.yaml"
            config.write_text("custom: {t2s_weights_path: gpt, vits_weights_path: sovits}")
            for name in ("gpt", "sovits", "ref"):
                (root / name).write_bytes(b"one")
            engine = TTSEngine(ref_audio_path="ref")
            with patch.object(local_voice_identity, "_listener", return_value=(5, 1, root, config)):
                original = local_voice_identity.local_voice_key(engine)
                self.assertIsNotNone(original)
                for option in engine.synthesis_options():
                    with self.subTest(option=option), patch.object(engine, option, "different"):
                        self.assertNotEqual(local_voice_identity.local_voice_key(engine), original)
                previous = original
                for name in ("gpt", "sovits", "ref"):
                    (root / name).write_bytes(b"replacement")
                    new = local_voice_identity.local_voice_key(engine)
                    self.assertIsNotNone(new)
                    self.assertNotEqual(new, previous)
                    previous = new
                config.write_text("invalid: [")
                self.assertIsNone(local_voice_identity.local_voice_key(engine))

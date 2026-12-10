import asyncio
from dataclasses import dataclass

from ..tts.gpt_sovits_tts import TTSEngine
from ..tts.local_voice_identity import local_voice_key
from ..utils.stream_audio import prepare_audio_payload


APPEARANCE_CUE = "잠깐만."


@dataclass(frozen=True)
class Voice:
    wav: str
    volumes: tuple[float, ...]
    slice_length: int


class FixedVoiceCache:
    """One completed cue in process memory. In-flight synthesis belongs to the server loop."""

    def __init__(self):
        self.key = None
        self.voice = None
        self.pending = {}

    async def payload(self, display, engine, synthesize):
        key = await asyncio.to_thread(local_voice_key, engine) if isinstance(engine, TTSEngine) else None
        if key is None:
            return await synthesize(APPEARANCE_CUE, display, None, engine)
        if key == self.key:
            voice = self.voice
        else:
            if key not in self.pending:
                self.pending[key] = asyncio.create_task(self._generate(key, engine, synthesize))
            # Interrupting one turn must not cancel synthesis for a second waiting turn.
            voice = await asyncio.shield(self.pending[key])
        packet = prepare_audio_payload(None, display_text=display)
        if voice:
            packet.update(audio=voice.wav, volumes=list(voice.volumes), slice_length=voice.slice_length)
        return packet

    async def _generate(self, key, engine, synthesize):
        try:
            packet = await synthesize(APPEARANCE_CUE, None, None, engine)
            if not packet.get("audio") or not packet.get("volumes"):
                return None
            voice = Voice(packet["audio"], tuple(packet["volumes"]), packet["slice_length"])
            if key == await asyncio.to_thread(local_voice_key, engine):
                self.key, self.voice = key, voice
            return voice
        finally:
            self.pending.pop(key, None)


appearance_voice = FixedVoiceCache()

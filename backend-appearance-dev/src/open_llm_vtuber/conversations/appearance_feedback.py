import asyncio
import json
from uuid import uuid4

from ..message_handler import message_handler
from .types import WebSocketSend


APPEARANCE_TIMEOUT = 2.0
ACTIVE_IDS = frozenset({"yf", "yfmz", "yjys1", "yjys2", "zs1"})
RESULT_STATUSES = frozenset({
    "applied", "already_applied", "rejected", "model_not_ready", "model_mismatch",
    "stale_turn", "timeout",
})
SUCCESS = frozenset({"applied", "already_applied"})
SET_COMMANDS = {
    "set:outfit.pajama_hood_up": "yf",
    "set:outfit.pajama_hood_down": "yfmz",
    "set:eyes.right_purple": "yjys1",
    "set:eyes.left_purple": "yjys2",
    "set:pose.arms_crossed": "zs1",
}
CLEAR_COMMANDS = {
    "clear:eyes.right_purple": {"yjys1"},
    "clear:eyes.left_purple": {"yjys2"},
    "clear-slot:outfit": {"yf", "yfmz"},
    "clear-slot:eyes": {"yjys1", "yjys2"},
    "clear-slot:pose": {"zs1"},
    "reset": ACTIVE_IDS,
}


def matches_appearance(command: str, ids: list[str]) -> bool:
    if command in SET_COMMANDS:
        return SET_COMMANDS[command] in ids
    return command in CLEAR_COMMANDS and not CLEAR_COMMANDS[command].intersection(ids)


async def request_appearance(
    send: WebSocketSend, scope: dict[str, str], command: str, *, playback=False,
) -> dict:
    action = {
        "action_id": uuid4().hex,
        **{key: scope[key] for key in ("conversation_id", "turn_id", "model_id", "speaker_id")},
        "requested_action": command,
    }

    async def send_action():
        await send(json.dumps({
            "type": "appearance",
            **scope,
            **action,
            "actions": {"appearance": [command]},
        }))

    def valid(message):
        status = message.get("status")
        ids = message.get("active_ids")
        return (
            all(message.get(key) == value for key, value in action.items())
            and isinstance(status, str) and status in RESULT_STATUSES
            and isinstance(ids, list) and len(ids) <= len(ACTIVE_IDS)
            and all(isinstance(item, str) and item in ACTIVE_IDS for item in ids)
            and len(set(ids)) == len(ids)
            and sum(item in ids for item in ("yf", "yfmz", "zs1")) <= 1
            and (status not in SUCCESS or matches_appearance(command, ids))
        )

    response = await message_handler.wait_for_response(
        scope["client_uid"], "appearance-result", action["action_id"],
        timeout=15.0 if playback else APPEARANCE_TIMEOUT, send=send_action, validate=valid,
    )
    return {
        **action,
        "status": response["status"] if response else "timeout",
        "active_ids": response["active_ids"] if response else None,
    }


async def request_on_playback(send, scope, commands, audio):
    """Register every result waiter before sending the single audio packet."""
    if not audio.get("audio"):
        return [{"requested_action": cmd, "status": "rejected", "active_ids": None} for cmd in commands]
    actions = []

    async def attach(raw):
        actions.append(json.loads(raw))
        if len(actions) == len(commands):
            await send(json.dumps({**audio, **scope, "playback_appearance": actions}))

    return await asyncio.gather(*(
        request_appearance(attach, scope, cmd, playback=True) for cmd in commands
    ))

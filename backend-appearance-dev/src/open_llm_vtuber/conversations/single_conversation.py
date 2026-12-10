from typing import Union, List, Dict, Any, Optional
import asyncio
import json
from contextlib import ExitStack
from urllib.parse import urlsplit
from uuid import uuid4
from loguru import logger
import numpy as np

from .conversation_utils import (
    create_batch_input,
    process_agent_output,
    send_conversation_start_signals,
    process_user_input,
    finalize_conversation_turn,
    cleanup_conversation,
    EMOJI_LIST,
)
from .types import WebSocketSend
from .tts_manager import TTSTaskManager
from .fixed_voice import APPEARANCE_CUE, appearance_voice
from .appearance_feedback import SUCCESS, matches_appearance, request_appearance, request_on_playback
from ..chat_history_manager import store_message
from ..service_context import ServiceContext

# Import necessary types from agent outputs
from ..agent.output_types import SentenceOutput, AudioOutput, DisplayText


async def process_single_conversation(
    context: ServiceContext,
    websocket_send: WebSocketSend,
    client_uid: str,
    user_input: Union[str, np.ndarray],
    images: Optional[List[Dict[str, Any]]] = None,
    session_emoji: str = np.random.choice(EMOJI_LIST),
    metadata: Optional[Dict[str, Any]] = None,
    appearance_request_id: Optional[str] = None,
    appearance_feedback: bool = False,
    playback_appearance: bool = False,
) -> str:
    """Process a single-user conversation turn

    Args:
        context: Service context containing all configurations and engines
        websocket_send: WebSocket send function
        client_uid: Client unique identifier
        user_input: Text or audio input from user
        images: Optional list of image data
        session_emoji: Emoji identifier for the conversation
        metadata: Optional metadata for special processing flags

    Returns:
        str: Complete response text
    """
    # Create TTSTaskManager for this conversation
    tts_manager = TTSTaskManager()
    full_response = ""  # Initialize full_response here
    model_at_start = context.live2d_model
    history_at_start = context.history_uid
    conf_at_start = context.character_config.conf_uid
    agent_at_start = context.agent_engine
    model_id = urlsplit(getattr(model_at_start, "model_info", {}).get("url", "")).path
    appearance_scope = None
    if appearance_request_id and model_at_start.live2d_model_name == "alexia":
        appearance_scope = {
            "appearance_request_id": appearance_request_id,
            "client_uid": client_uid,
            "conf_uid": conf_at_start,
        }
    feedback_enabled = bool(
        appearance_feedback and appearance_scope and model_id
        and callable(getattr(agent_at_start, "finalize_appearance", None))
    )
    appearance_scope_closed = False
    private_log = ExitStack()
    if feedback_enabled:
        appearance_scope.update({
            "conversation_id": history_at_start or client_uid,
            "turn_id": uuid4().hex,
            "model_id": model_id,
            "speaker_id": client_uid,
        })

    def still_current() -> bool:
        return (
            context.live2d_model is model_at_start
            and context.history_uid == history_at_start
            and context.character_config.conf_uid == conf_at_start
            and context.agent_engine is agent_at_start
        )

    async def deliver(output):
        return await process_agent_output(
            output=output,
            character_config=context.character_config,
            live2d_model=context.live2d_model,
            tts_engine=context.tts_engine,
            websocket_send=websocket_send,
            tts_manager=tts_manager,
            translate_engine=context.translate_engine,
            appearance_scope=appearance_scope if not feedback_enabled and still_current() else None,
        )

    try:
        # Send initial signals
        await send_conversation_start_signals(websocket_send, appearance_scope)
        logger.info(f"New Conversation Chain {session_emoji} started!")

        # Process user input
        input_text = await process_user_input(
            user_input, context.asr_engine, websocket_send
        )
        private_turn = getattr(agent_at_start, "private_file_turn", None)
        if callable(private_turn) and private_turn(input_text):
            private_log.enter_context(logger.contextualize(private_document=True))

        # Create batch input
        batch_input = create_batch_input(
            input_text=input_text,
            images=images,
            from_name=context.character_config.human_name,
            metadata={**(metadata or {}), "appearance_draft": True} if feedback_enabled else metadata,
        )

        # Store user message (check if we should skip storing to history)
        skip_history = metadata and metadata.get("skip_history", False)
        if context.history_uid and not skip_history:
            store_message(
                conf_uid=context.character_config.conf_uid,
                history_uid=context.history_uid,
                role="human",
                content=input_text,
                name=context.character_config.human_name,
            )

        if skip_history:
            logger.debug("Skipping storing user input to history (proactive speak)")

        logger.info(f"User input: {input_text}")
        if images:
            logger.info(f"With {len(images)} images")

        try:
            # agent.chat yields Union[SentenceOutput, Dict[str, Any]]
            agent_output_stream = agent_at_start.chat(batch_input)
            buffered = []
            commands = []

            async for output_item in agent_output_stream:
                if (
                    isinstance(output_item, dict)
                    and output_item.get("type") == "tool_call_status"
                ):
                    # Handle tool status event: send WebSocket message
                    output_item["name"] = context.character_config.character_name
                    logger.debug(f"Sending tool status update: {output_item}")

                    await websocket_send(json.dumps(output_item))

                elif isinstance(output_item, (SentenceOutput, AudioOutput)):
                    if feedback_enabled:
                        buffered.append(output_item)
                        if output_item.actions and output_item.actions.appearance:
                            commands.extend(output_item.actions.appearance)
                    else:
                        full_response += await deliver(output_item)
                else:
                    logger.warning(
                        f"Received unexpected item type from agent chat stream: {type(output_item)}"
                    )
                    logger.debug(f"Unexpected item content: {output_item}")

            if feedback_enabled:
                output_stream = None
                tool_result = None
                if commands:
                    results = []
                    if playback_appearance:
                        cue = APPEARANCE_CUE
                        display = DisplayText(cue, context.character_config.character_name, context.character_config.avatar)
                        audio = await appearance_voice.payload(display, context.tts_engine, tts_manager.synthesize_payload)
                        if not still_current():
                            return ""
                        results = await request_on_playback(websocket_send, appearance_scope, commands, audio)
                        if audio.get("audio"):
                            full_response += cue + " "
                    else:
                        for command in commands:
                            if not still_current():
                                return ""
                            results.append(await request_appearance(websocket_send, appearance_scope, command))
                    if not still_current():
                        return ""
                    await websocket_send(json.dumps({
                        "type": "appearance-turn-end", **appearance_scope,
                    }))
                    appearance_scope_closed = True
                    active_ids = results[-1]["active_ids"]
                    verified = active_ids is not None and all(
                        result["status"] in SUCCESS
                        and matches_appearance(result["requested_action"], active_ids)
                        for result in results
                    )
                    tool_result = {
                        "results": [
                            {key: result[key] for key in ("requested_action", "status", "active_ids")}
                            for result in results
                        ],
                        "active_ids": active_ids,
                        "all_requested_changes_confirmed": verified,
                    }
                if (tool_result or batch_input.metadata.get("verified_lookup")
                        or batch_input.metadata.get("appearance_lookup_reply")
                        or batch_input.metadata.get("appearance_required")):
                    output_stream = agent_at_start.finalize_appearance(batch_input, tool_result)
                if output_stream:
                    async for output in output_stream:
                        if not still_current():
                            return ""
                        full_response += await deliver(output)
                else:
                    for output in buffered:
                        if not still_current():
                            return ""
                        full_response += await deliver(output)

        except Exception as e:
            logger.exception(
                f"Error processing agent response stream: {e}"
            )  # Log with stack trace
            await websocket_send(
                json.dumps(
                    {
                        "type": "error",
                        "message": f"Error processing agent response: {str(e)}",
                    }
                )
            )
            # full_response will contain partial response before error
        # --- End processing agent response ---

        if appearance_scope and not appearance_scope_closed:
            await websocket_send(json.dumps({
                "type": "appearance-turn-end",
                **appearance_scope,
            }))

        await finalize_conversation_turn(
            tts_manager=tts_manager,
            websocket_send=websocket_send,
            client_uid=client_uid,
        )

        if feedback_enabled:
            if not still_current():
                return ""
            if full_response:
                agent_at_start.remember_appearance_reply(full_response, batch_input)

        if context.history_uid and full_response:  # Check full_response before storing
            store_message(
                conf_uid=context.character_config.conf_uid,
                history_uid=context.history_uid,
                role="ai",
                content=full_response,
                name=context.character_config.character_name,
                avatar=context.character_config.avatar,
            )
            logger.info(f"AI response: {full_response}")

        return full_response  # Return accumulated full_response

    except asyncio.CancelledError:
        logger.info(f"🤡👍 Conversation {session_emoji} cancelled because interrupted.")
        raise
    except Exception as e:
        logger.error(f"Error in conversation chain: {e}")
        await websocket_send(
            json.dumps({"type": "error", "message": f"Conversation error: {str(e)}"})
        )
        raise
    finally:
        cleanup_conversation(tts_manager, session_emoji)
        private_log.close()

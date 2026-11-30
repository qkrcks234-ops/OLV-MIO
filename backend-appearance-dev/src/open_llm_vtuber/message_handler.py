from typing import Awaitable, Callable, Dict, Optional, Tuple
import asyncio
from loguru import logger
from collections import defaultdict


class MessageHandler:
    def __init__(self):
        self._response_events: Dict[
            str, Dict[Tuple[str, Optional[str]], tuple[asyncio.Event, Optional[Callable[[dict], bool]]]]
        ] = defaultdict(dict)
        self._response_data: Dict[str, Dict[Tuple[str, Optional[str]], dict]] = (
            defaultdict(dict)
        )

    async def wait_for_response(
        self,
        client_uid: str,
        response_type: str,
        request_id: str | None = None,
        timeout: float | None = None,
        send: Callable[[], Awaitable[None]] | None = None,
        validate: Callable[[dict], bool] | None = None,
    ) -> Optional[dict]:
        """
        Wait for a response of specific type and optional request_id from a client.

        Args:
            client_uid: Client identifier
            response_type: Type of response to wait for
            request_id: Optional identifier for the specific request
            timeout: Optional timeout in seconds. If None, wait indefinitely

        Returns:
            Optional[dict]: Response data if received, None if timeout
        """
        event = asyncio.Event()
        response_key = (response_type, request_id)
        self._response_events[client_uid][response_key] = (event, validate)

        async def exchange():
            if send:
                await send()
            await event.wait()

        try:
            if timeout is not None:
                await asyncio.wait_for(exchange(), timeout)
            else:
                await exchange()

            return self._response_data.get(client_uid, {}).pop(response_key, None)
        except asyncio.TimeoutError:
            logger.warning(
                f"Timeout waiting for {response_type} (ID: {request_id}) from {client_uid}"
            )
            return None
        finally:
            self._response_events.get(client_uid, {}).pop(response_key, None)
            self._response_data.get(client_uid, {}).pop(response_key, None)

    def handle_message(self, client_uid: str, message: dict) -> None:
        """
        Process an incoming message, potentially matching a response event waiting.

        Args:
            client_uid: Client identifier
            message: Message data dictionary, expected to contain 'type' and optionally 'request_id'
        """
        msg_type = message.get("type")
        request_id = message.get("request_id")
        if not isinstance(msg_type, str) or (request_id is not None and not isinstance(request_id, str)):
            return

        response_key = (msg_type, request_id)

        waiter = self._response_events.get(client_uid, {}).get(response_key)
        if waiter:
            event, validate = waiter
            if event.is_set() or (validate and not validate(message)):
                return
            self._response_data[client_uid][response_key] = message
            event.set()

    def cleanup_client(self, client_uid: str) -> None:
        """
        Cleanup all events and cached data for a given client.

        Args:
            client_uid: Client identifier
        """
        if client_uid in self._response_events:
            for event, _ in self._response_events[client_uid].values():
                event.set()
            self._response_events.pop(client_uid)
            self._response_data.pop(client_uid, None)


message_handler = MessageHandler()

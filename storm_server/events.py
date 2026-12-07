"""Per-session event streams: thread-safe publishing, replay after reconnects, SSE encoding.

Engines run on worker threads and publish from there; numbering and delivery happen
on the event loop so that every subscriber sees one order. Every event is idempotent
for the client (turns carry their index, the mind map is sent whole), so an event
that is also already part of a snapshot does no harm.
"""

import asyncio
import json
from collections import deque
from typing import AsyncIterator, Optional

REPLAY_LIMIT = 1000
HEARTBEAT_S = 15.0
_CLOSED = object()


class EventBus:
    def __init__(self, loop: asyncio.AbstractEventLoop, replay: int = REPLAY_LIMIT):
        self.loop = loop
        self.seq = 0
        self.buffer: deque = deque(maxlen=replay)
        self.subscribers: set[asyncio.Queue] = set()
        self._closed = False

    @property
    def closed(self) -> bool:
        return self._closed

    def publish(self, type: str, data) -> None:
        """Safe to call from any thread."""
        if self._closed or self.loop.is_closed():
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is self.loop:
            self._deliver(type, data)
        else:
            try:
                self.loop.call_soon_threadsafe(self._deliver, type, data)
            except RuntimeError:
                pass

    def close(self) -> None:
        """End all open streams cleanly (e.g. on server shutdown). Safe from any thread or signal handler."""
        if self._closed:
            return
        self._closed = True
        if not self.loop.is_closed():
            try:
                self.loop.call_soon_threadsafe(self._notify_closed)
            except RuntimeError:
                pass

    def _notify_closed(self) -> None:
        for queue in list(self.subscribers):
            queue.put_nowait(_CLOSED)

    def _deliver(self, type: str, data) -> None:
        if self._closed:
            return
        self.seq += 1
        event = {"seq": self.seq, "type": type, "data": data}
        self.buffer.append(event)
        for queue in list(self.subscribers):
            queue.put_nowait(event)

    async def stream(self, after: Optional[int]) -> AsyncIterator[dict]:
        """Events after `after`, then live ones. Yields a `resync` if some were lost."""
        if self._closed:
            return
        queue: asyncio.Queue = asyncio.Queue()
        self.subscribers.add(queue)
        try:
            if self._closed:
                return
            last = self.seq
            if after is not None and after > last:
                # The client saw events this bus never sent: the server has restarted.
                yield {"seq": last, "type": "resync", "data": None}
            elif after is not None and after < last:
                oldest = self.buffer[0]["seq"] if self.buffer else last + 1
                if after + 1 < oldest:
                    yield {"seq": last, "type": "resync", "data": None}
                else:
                    for event in [e for e in self.buffer if after < e["seq"] <= last]:
                        if self._closed:
                            return
                        yield event
            # Anything published from here on, including during the replay, is queued.
            while not self._closed:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=HEARTBEAT_S)
                except asyncio.TimeoutError:
                    if self._closed:
                        return
                    yield None
                    continue
                if event is _CLOSED:
                    return
                if event["seq"] > last:
                    last = event["seq"]
                    yield event
        finally:
            self.subscribers.discard(queue)


def sse_encode(event: Optional[dict]) -> str:
    if event is None:
        return ": keep-alive\n\n"
    return f"id: {event['seq']}\nevent: {event['type']}\ndata: {json.dumps(event['data'])}\n\n"

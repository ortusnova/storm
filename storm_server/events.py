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


class EventBus:
    def __init__(self, loop: asyncio.AbstractEventLoop, replay: int = REPLAY_LIMIT):
        self.loop = loop
        self.seq = 0
        self.buffer: deque = deque(maxlen=replay)
        self.subscribers: set[asyncio.Queue] = set()

    def publish(self, type: str, data) -> None:
        """Safe to call from any thread."""
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is self.loop:
            self._deliver(type, data)
        else:
            self.loop.call_soon_threadsafe(self._deliver, type, data)

    def _deliver(self, type: str, data) -> None:
        self.seq += 1
        event = {"seq": self.seq, "type": type, "data": data}
        self.buffer.append(event)
        for queue in list(self.subscribers):
            queue.put_nowait(event)

    async def stream(self, after: Optional[int]) -> AsyncIterator[dict]:
        """Events after `after`, then live ones. Yields a `resync` if some were lost."""
        queue: asyncio.Queue = asyncio.Queue()
        self.subscribers.add(queue)
        try:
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
                        yield event
            # Anything published from here on, including during the replay, is queued.
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=HEARTBEAT_S)
                except asyncio.TimeoutError:
                    yield None
                    continue
                if event["seq"] > last:
                    last = event["seq"]
                    yield event
        finally:
            self.subscribers.discard(queue)


def sse_encode(event: Optional[dict]) -> str:
    if event is None:
        return ": keep-alive\n\n"
    return f"id: {event['seq']}\nevent: {event['type']}\ndata: {json.dumps(event['data'])}\n\n"

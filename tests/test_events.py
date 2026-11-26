import asyncio

from storm_server.events import EventBus


async def first(bus, after, n=1):
    out = []
    async for event in bus.stream(after):
        out.append(event)
        if len(out) == n:
            return out


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 2))


def test_replay_after_a_given_event():
    async def go():
        bus = EventBus(asyncio.get_running_loop())
        for i in range(5):
            bus.publish("x", i)
        return await first(bus, 2, n=3)

    assert [e["data"] for e in run(go())] == [2, 3, 4]


def test_resync_when_events_were_dropped():
    async def go():
        bus = EventBus(asyncio.get_running_loop(), replay=2)
        for i in range(5):
            bus.publish("x", i)
        return await first(bus, 1)

    assert run(go())[0]["type"] == "resync"


def test_resync_when_the_client_is_ahead_after_a_restart():
    async def go():
        bus = EventBus(asyncio.get_running_loop())
        bus.publish("x", 0)
        return await first(bus, 57)

    assert run(go())[0]["type"] == "resync"


def test_events_from_worker_threads_arrive_in_order():
    async def go():
        loop = asyncio.get_running_loop()
        bus = EventBus(loop)
        consumer = asyncio.create_task(first(bus, None, n=50))
        await asyncio.sleep(0)
        await asyncio.to_thread(lambda: [bus.publish("x", i) for i in range(50)])
        return await consumer

    events = run(go())
    assert [e["data"] for e in events] == list(range(50))
    assert [e["seq"] for e in events] == list(range(1, 51))

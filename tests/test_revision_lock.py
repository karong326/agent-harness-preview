import asyncio
from agent_harness.tasks.revision_lock import revision_guard


def test_separate_workers_serialize_updates_without_blocking_the_event_loop(tmp_path):
    async def scenario():
        active=0;peak=0;completed=[];ticks=0
        async def worker(number):
            nonlocal active,peak
            async with revision_guard(tmp_path,'user','conversation'):
                active+=1;peak=max(peak,active)
                await asyncio.sleep(.04)
                completed.append(number);active-=1
        async def ticker():
            nonlocal ticks
            for _ in range(8):ticks+=1;await asyncio.sleep(.01)
        await asyncio.gather(worker(1),worker(2),ticker())
        assert peak==1 and completed==[1,2] and ticks==8
    asyncio.run(scenario())

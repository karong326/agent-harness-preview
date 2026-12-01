import anyio
from agent_harness.infrastructure.database import Database

def test_cancel_scope_does_not_interrupt_session_exit():
    closed=[]
    class Session:
        async def __aenter__(self): return self
        async def __aexit__(self,*args):
            await anyio.sleep(0)
            closed.append(True)
    database=object.__new__(Database)
    database.sessions=Session
    async def run():
        with anyio.CancelScope() as scope:
            async with database.session():
                scope.cancel()
                await anyio.sleep(0)
        assert closed==[True]
    anyio.run(run)

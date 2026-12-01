"""Protect the Windows CLI server against psycopg's unsupported Proactor loop.

``run_local_server`` is the CLI-to-Uvicorn boundary. A tiny in-process server
double records the *actual running event loop* without opening a port; this
detects regressions in loop selection while the HTTP and database layers retain
their own integration tests.
"""

import asyncio

import agent_harness.cli as cli


def test_windows_server_uses_selector_event_loop(monkeypatch):
    observed = []

    class ProbeServer:
        async def serve(self):
            observed.append(isinstance(asyncio.get_running_loop(), asyncio.SelectorEventLoop))

    monkeypatch.setattr("platform.system", lambda: "Windows")
    monkeypatch.setattr("uvicorn.Config", lambda app, host, port: object())
    monkeypatch.setattr("uvicorn.Server", lambda config: ProbeServer())

    cli.run_local_server(object(), 8765)

    assert observed == [True]


def test_linux_container_can_explicitly_bind_its_internal_interface(monkeypatch):
    from agent_harness import cli
    import uvicorn
    calls=[]
    monkeypatch.setattr(cli.platform,'system',lambda:'Linux')
    monkeypatch.setattr(uvicorn,'run',lambda app,**kwargs:calls.append(kwargs))
    cli.run_local_server(object(),8766,host='0.0.0.0')
    assert calls[0]['host']=='0.0.0.0'

def test_default_bind_stays_loopback(monkeypatch):
    from agent_harness import cli
    import uvicorn
    calls=[]
    monkeypatch.setattr(cli.platform,'system',lambda:'Linux')
    monkeypatch.setattr(uvicorn,'run',lambda app,**kwargs:calls.append(kwargs))
    cli.run_local_server(object(),8766)
    assert calls[0]['host']=='127.0.0.1'

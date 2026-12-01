"""集成测试专用的真实 stdio MCP 服务。

test_integrations 启动此独立进程，经官方 MCP adapter 发现并调用 echo；
用于验证协议、工具 schema 与同步/异步桥接，不连接任何外部业务系统。
"""
from mcp.server.fastmcp import FastMCP

server = FastMCP("harness-test")


@server.tool()
def echo(text: str) -> str:
    """Return the submitted text for protocol verification."""
    return text


if __name__ == "__main__":
    server.run(transport="stdio")

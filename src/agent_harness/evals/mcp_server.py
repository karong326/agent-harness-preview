'用于离线评测数据集的本机 stdio MCP 固定测试服务。'

from mcp.server.fastmcp import FastMCP

server = FastMCP('harness-eval')


@server.tool()
def echo(text: str) -> str:
    '返回固定测试文本，不执行外部输入输出。'
    return text


if __name__ == '__main__':
    server.run(transport='stdio')

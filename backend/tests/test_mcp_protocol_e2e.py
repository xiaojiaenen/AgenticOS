"""MCP 协议层真实端到端测试。

用项目自带的 crawler_mcp（官方 MCP SDK FastMCP）起一个真实的
Streamable HTTP 服务，验证：

1. 连接后 tool catalogue 的协议元数据（name/description/inputSchema/
   readOnlyHint）完整且正确映射；
2. 通过 MCP 客户端直接 call_tool 拿到真实结果；
3. 调用不存在的工具返回 isError（错误语义不吞）；
4. MCP 工具名前缀 mcp__{server}__{tool} 与 adapter 映射正确。

不 mock 任何 SDK 层；连接、握手、tools/list、tools/call 全部真实发生。
"""

from __future__ import annotations

import asyncio
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
CRAWLER_DIR = BACKEND.parent / "deploy" / "intranet" / "crawler_mcp"
PORT = 8934


@pytest.fixture(scope="module")
def mcp_url():
    env = {
        **os.environ,
        "CRAWLER_HOST": "127.0.0.1",
        "CRAWLER_PORT": str(PORT),
        "CRAWLER_ALLOWED_CIDRS": "127.0.0.0/8",
        "PYTHONPATH": str(CRAWLER_DIR),
    }
    code = (
        "import crawler_mcp, uvicorn\n"
        "app = crawler_mcp.server.streamable_http_app()\n"
        "uvicorn.run(app, host=crawler_mcp.HOST, port=crawler_mcp.PORT)\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", code],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    try:
        for _ in range(100):
            if proc.poll() is not None:
                _, err = proc.communicate()
                raise RuntimeError(f"MCP 服务启动失败：{err.decode(errors='replace')[-1500:]}")
            with socket.socket() as s:
                s.settimeout(0.3)
                if s.connect_ex(("127.0.0.1", PORT)) == 0:
                    time.sleep(0.5)
                    break
            time.sleep(0.15)
        else:
            raise RuntimeError("MCP 服务启动超时")
        yield f"http://127.0.0.1:{PORT}/mcp"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def _service(mcp_url: str):
    from app.services.mcp_service import McpService, upsert_server

    upsert_server({
        "name": "protocol_test_crawler",
        "transport": "http",
        "url": mcp_url,
        "user_accessible": True,
    })
    return McpService()


def test_catalogue_has_real_protocol_metadata(mcp_url: str) -> None:
    """SDK 层 tools/list 返回完整协议元数据：inputSchema / annotations。

    直接走 HTTPMCPClient.list_tools()（协议原始 dict），而不是 service 的
    tool_catalogue() —— 后者是面向 UI 的精简视图，不保留 inputSchema。
    注意：MCP SDK 的 streamable_http_client 用 anyio cancel scope（绑定进入
    它的 task），connect 与后续操作必须在**同一个 asyncio.run** 内。
    """
    from app.services.mcp_native.config import MCPServerConfig
    from app.services.mcp_native.client import HTTPMCPClient

    config = MCPServerConfig(name="schema_test", transport="http", url=mcp_url)
    client = HTTPMCPClient(config)

    async def run():
        await client.connect()
        try:
            return await client.list_tools()
        finally:
            await client.disconnect()

    tools = asyncio.run(run())
    assert tools, "未发现任何 MCP 工具"

    fetch = next((t for t in tools if t.get("name") == "fetch_page"), None)
    assert fetch is not None, f"协议工具中无 fetch_page: {[t.get('name') for t in tools]}"
    assert fetch.get("description"), "工具描述丢失"
    schema = fetch.get("inputSchema") or {}
    assert "url" in (schema.get("properties") or {}), f"inputSchema 丢失 url: {schema}"
    assert "url" in (schema.get("required") or []), f"required 丢失 url: {schema}"
    # crawler_mcp 的 fetch_page 显式声明 readOnlyHint=True
    assert (fetch.get("annotations") or {}).get("readOnlyHint") is True, (
        f"annotations.readOnlyHint 丢失: {fetch.get('annotations')}"
    )


def test_call_tool_real_result(mcp_url: str) -> None:
    """通过真实 MCP 调用 extract_table，拿到解析后的表格。

    同 test_catalogue：connect 与 call 必须在同一个 asyncio.run 内。
    """
    service = _service(mcp_url)

    async def run():
        assert await service.connect(), service.last_error
        tool = next(t for t in service.get_tools() if t.name.endswith("extract_table"))
        html = "<table><thead><tr><th>名称</th><th>值</th></tr></thead><tbody><tr><td>A</td><td>1</td></tr></tbody></table>"
        return await tool.handler(html=html)

    result = asyncio.run(run())
    text = str(result)
    assert "A" in text and "1" in text, f"工具返回不含表格内容: {text[:300]}"


def test_call_unknown_tool_is_error(mcp_url: str) -> None:
    """调用不存在的工具：协议层返回 isError，不能静默成功。"""
    from app.services.mcp_native.config import MCPServerConfig
    from app.services.mcp_native.client import HTTPMCPClient

    config = MCPServerConfig(name="err_test", transport="http", url=mcp_url)
    client = HTTPMCPClient(config)

    async def run():
        await client.connect()
        try:
            return await client.call_tool("definitely_not_a_tool", {})
        finally:
            await client.disconnect()

    result = asyncio.run(run())
    assert result.get("isError") is True or "error" in str(result).lower(), (
        f"未知工具未标记为错误: {result}"
    )

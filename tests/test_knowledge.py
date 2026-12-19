"""Exercise the actual MCP handlers without opening FL Studio."""
import asyncio

from fllink import mcp_server
from fllink.knowledge import TOPICS


def test_knowledge_offline(monkeypatch):
    def offline():
        raise AssertionError("knowledge must not access the current project")

    monkeypatch.setattr(mcp_server, "_session", offline)
    server = mcp_server.server

    async def check():
        async def read(uri):
            item, = await server.read_resource(uri)
            assert item.mime_type == "text/markdown"
            return item.content

        async def ask(**args):
            result = await server.call_tool("search_knowledge", args)
            assert not result.is_error
            return result.content[0].text

        uris = {str(r.uri) for r in await server.list_resources()}
        index = await read("fllink://knowledge/index")
        assert index == await ask()
        assert len(TOPICS) >= 6
        for slug, (title, body) in TOPICS.items():
            uri = f"fllink://knowledge/{slug}"
            assert uri in uris and uri in index
            article = await read(uri)
            assert title in article and body in article
            assert article == await ask(query=slug)
            assert article == await ask(query=uri)
        for query in ("Kick und Bass", "true peak", "Stimme"):
            assert "fllink://knowledge/" in await ask(query=query)

    asyncio.run(check())

"""A local MCP client with a disposable synthetic workspace and no model."""
import asyncio
import json
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from vera_data.demo import QUESTION


async def run():
    params = StdioServerParameters(command=sys.executable, args=[
        "-I", "-B", "-X", "utf8", "-m", "nexus.studio", "mcp",
        "--synthetic", "--share-schema", "--preview", "1",
    ])
    async with stdio_client(params) as (reader, writer):
        async with ClientSession(reader, writer) as client:
            await client.initialize()
            tools = (await client.list_tools()).tools
            if not tools or not all(t.annotations and t.annotations.readOnlyHint for t in tools):
                raise RuntimeError("Expected a read-only tool set")

            async def call(tool, args):
                reply = await client.call_tool(tool, args)
                if reply.isError:
                    raise RuntimeError(f"Failed call: {tool}")
                return reply.structuredContent or json.loads(reply.content[0].text)

            info = await call("nexus_catalog", {})
            req = dict(question=QUESTION, snapshot=info["snapshot"])
            data = await call("nexus_ask", req)
            if data["status"] != "candidate" or data["published"] or data["source_writes"]:
                raise RuntimeError("No verified read-only result")
            values = dict(zip(data["columns"], map(int, data["rows"][0]), strict=True))
            if (values["documents"], values["with_both"], values["with_neither"]) != (282, 91, 50):
                raise RuntimeError("Unexpected visit counts")
            wrong = ("1" if info["snapshot"][0]=="0" else "0") + info["snapshot"][1:]
            stale = await call("nexus_ask", dict(req, snapshot=wrong))
            if stale.get("rows") or stale["status"] == "candidate":
                raise RuntimeError("A different snapshot must not produce a candidate")
            return {"tools": sorted(t.name for t in tools), "visits": values["documents"],
                    "both": values["with_both"], "neither": values["with_neither"],
                    "changed_snapshot": stale["status"], "published": False}


if __name__ == "__main__":
    print(json.dumps(asyncio.run(asyncio.wait_for(run(), timeout=90)), indent=2))

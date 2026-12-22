# Ask through a local agent

[Home](../README.md) · [Local workspace](quickstart.md) · [Security](../SECURITY.md)

A local MCP client can ask the same question as the workspace. The client runs a process over standard input and output. That process reads one registered workspace. An external agent might transmit what it reads to its own service. Check the agent's permissions and data destination before connecting a real source.

## First connection

Use a new environment at the root of the unpacked source tree.

```bash
python -m pip install ".[agent]"
python examples/agent_client.py
```

The [client](../examples/agent_client.py) starts a temporary server on synthetic records, checks the tool annotations, reads the catalog, and submits a question bound to its snapshot. It expects **282** visits, **91** with both records, **50** with neither, and `published: false`. A second request with a changed fingerprint must return `blocked` without rows. No API key is needed.

Generate a client configuration without changing any client settings.

```bash
nexus-local mcp-config --synthetic --share-schema --preview 1
nexus-local mcp-config --synthetic --share-schema --preview 1 --format codex
```

Choose one format and review the executable and arguments before adding them to the trusted client's MCP settings. The JSON format is the default. The Codex format is a TOML snippet. Use `--format powershell` to print a registration command for review. On the portable Windows build use `.\Nexus.cmd` in place of `nexus-local`. Keep the extracted directory in place for as long as the registration is active.

## Grant a limited view

1. Inspect an existing registration with `nexus-local open --review ./workspace.json`. Check the named sources and allowed columns. Start with a disposable synthetic registration if you are learning the interface.
2. Use the workspace connection wizard or print `nexus-local mcp-config --config ./workspace.json --share-schema --preview 0`. The generated arguments include the approved registration fingerprint. Keep this binding. A registration identifies what can be opened. A snapshot identifies the data observed by a question.
3. With a zero preview limit, use the catalog to check scope. The schema can disclose names, types and relationships. Permit result rows only after checking who receives them. The allowed range is 0–20.
4. On a change, open and review the registration again. To revoke a registration stop the existing MCP process, remove the entry and reload the client. Revoke access at the source too if its credentials are no longer authorized.

## Working contract

| Tool | What the agent should do |
|---|---|
| `nexus_catalog` | Read the allowed sources and snapshot before deciding how to proceed |
| `nexus_ask` | Ask a business question and carry forward the snapshot |
| `nexus_measure`, `nexus_cohort`, `nexus_balance` | Request structured calculations with declared units and scope |
| `nexus_coverage`, `nexus_checklist`, `nexus_analyze` | Inspect coverage or use a bounded operator on the available handles |

Read each input schema through `list_tools`. A blocked call, a missing fact and a zero count mean different things. Require a new catalog after a snapshot change. A candidate is a local preview. The MCP server has no general SQL, shell, mutation or dataset release tool. This constraint applies to this server. Other tools in the host client can have different privileges.

For an agent that supports instruction directories, `nexus-local skill --out ./skills` writes a new `nexus-data` directory containing [the instructions](../src/nexus/studio/skills/nexus-data/SKILL.md). It leaves the MCP registration and security policy to the host.

[Server implementation](../src/nexus/studio/mcp.py) · [Session checks](../src/nexus/studio/session.py) · [Connection descriptor](../src/nexus/studio/connection.py)

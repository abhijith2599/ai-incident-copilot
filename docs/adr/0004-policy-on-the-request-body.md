# 0004. Decide about a tool call from the request body

## Context
The MCP server must refuse a tool that the caller's role may not use. The 2026 protocol adds the headers `Mcp-Method`
and `Mcp-Name`, so a gateway could decide without reading the body, and the first design did that.

A test against the Python SDK (2.4.1) showed that this can be bypassed: the server still accepts clients of older
protocol versions, and those may leave the headers out or send a false name while the body names another tool.

## Decision
- The policy runs inside the server, in the SDK's middleware, on the tool name and arguments of the parsed body.
- Arguments are validated once. The policy, the audit row and the tool all use that same validated object.
- The order is fixed: token, allowed method, rate limit, validation, policy, audit row, tool, outcome.
- If the audit row can't be written within 2 seconds, the tool does not run.
- Headers are never trusted. A request whose headers contradict its body is refused or judged by its body.
- One server with a policy per role replaces the planned four servers.

## Consequences
- The rules hold for every client and protocol version, and one place has to be tested.
- A proxy in front of the server can't make the decision on its own.
- The server depends on how the SDK calls its middleware, so the SDK stays pinned to 2.4.x.
- Without its database the server answers no tool call. For evidence that must be accountable this is intended.

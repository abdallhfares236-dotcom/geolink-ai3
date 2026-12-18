# External A2A and MCP live discovery

Run from the repository root:

```bash
python external_agent_live_check.py
```

Configure the endpoint values in the process environment (never commit tokens):

- `GEOLINK_A2A_BASE_URL`: trusted A2A service origin/base URL.
- `GEOLINK_A2A_BEARER_TOKEN`: optional bearer token when the Agent Card requires it.
- `GEOLINK_MCP_ENDPOINT`: trusted MCP Streamable HTTP endpoint.
- `GEOLINK_MCP_BEARER_TOKEN`: optional bearer token.

The A2A check fetches and validates the Agent Card and its same-origin JSON-RPC endpoint. The MCP check negotiates protocol initialization and retrieves tool proposals. It does not approve or invoke any remote tool. Redirects, insecure non-loopback HTTP, invalid endpoint origins and unsupported response shapes are rejected by the clients.

This preflight proves endpoint reachability and protocol discovery only. It does not prove task submission/completion/cancellation against an A2A agent, OAuth client-credentials configuration, or safe MCP tool execution. Those require an explicitly trusted endpoint, credentials, approved task/tool permissions, and a separate bounded acceptance test.

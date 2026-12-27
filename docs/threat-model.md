# Threat model of the MCP tool server

The server gives an AI agent, or another MCP client, read-only evidence about a running system. The evidence itself is
untrusted: whoever can send a request to the shop can put text into its logs.

## What is protected
- The observed system: nothing here can change it.
- Secrets that end up in logs, traces or diffs.
- The boundary between roles, services and incidents.
- The audit log: which call was made, by whom, and how it ended.
- The answers of recorded incidents, which would make an evaluation worthless.

## Who might attack
| Attacker | Can do |
|---|---|
| Anyone who can reach the port | Send any bytes, open many connections |
| A client with a valid token | Call its tools with any arguments, as often as it likes |
| Someone who writes into the telemetry | Put instructions, fake evidence or invisible characters into logs, commits and diffs |
| A language model misled by that text | Ask for tools, services or incidents it should not see |

## Defences
| Threat | Defence |
|---|---|
| Forged token | EdDSA only, checked issuer and audience; the server holds only the public key |
| Stolen token | Works until it expires, at most one hour |
| Calling a forbidden tool | Deny by default, decided from the request body ([ADR 0004](adr/0004-policy-on-the-request-body.md)). A forbidden tool looks like an unknown one |
| Reading another incident | The data source is part of the token, never an argument |
| Seeing a hidden service | Services outside the role are removed from lists, graphs, traces and addresses |
| Query injection | Arguments are typed; text is only ever matched literally |
| Floods | Rate limit on tool calls per subject; limits on calls in flight, request size and time per call; connections that send or read too slowly are closed |
| Leaking secrets | Text is cleaned of invisible characters and terminal codes, then masked, then cut, in that order. Server logs carry no exception text |
| Prompt injection through logs | Every answer is marked as untrusted data, hidden characters are removed, and code hidden in a diff is made visible |
| Denying a call afterwards | The audit row is written before the tool runs; database triggers refuse to delete it or to change more than filling in its outcome once |
| Browser on the same machine | Host and Origin are checked; the port listens on 127.0.0.1 only |
| Break-out from the process | Container without root, capabilities, provider keys or answers; only `/tmp` is writable |

## How it was tested
Before the server was merged, a separate automated review attacked the built container over HTTP with a real database:
forged tokens, contradicting headers, old protocol versions, injections, floods, cancelled calls and a stopped database.
No call ran without an audit row, and no secret or forbidden tool leaked. The attacks did find two ways to take the
server down without a token, silent connections and requests sent without waiting for answers. Both are fixed, were
attacked again and have tests.

## Known limits
- **Prompt injection is reduced, not solved.** The marker helps only if the model respects it. Tools that change
  something will need a person's approval, whatever the model says.
- Free text of a visible service can mention a hidden one, so a role that must not learn about a service should not read
  the logs of its callers.
- The audit log holds tool calls. Rejected tokens and requests for the tool list are not in it, and calls over the rate
  limit leave one row per minute and subject. The server's own database login owns the table and could remove the triggers.
- Both roles that ship today may see every service of the demo shop, so hiding services has no effect there yet.
- There is no TLS. The server is meant for the local machine or behind a proxy that adds it.
- A token can't be revoked before it expires.
- **The compose stack is a local demo, not a production network.** Separate compose networks hide names, not
  addresses: on Docker Desktop a container can still reach published host ports and the addresses of other networks. So
  the shop could connect to the tool server and, with the default local password, to its database and forge audit rows. The token protects the tools; a real deployment also needs its own network,
  its own database password and a login that can only add audit rows and their outcome.
- Many subjects with valid tokens can together take all places for calls. Tokens are given out by the operator.
- A client that keeps reconnecting can fill the connection limit for up to ten seconds at a time.
- The rate limit lives in the process: a second instance would have its own.
- If the database stops while a tool runs, the answer is still returned and its outcome is missing from the audit log.
- Masking knows common key formats and passwords in addresses. A secret in another form passes.
- A coding agent on the developer's own machine can read the repository, including the answers of practice incidents.

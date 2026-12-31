# Threat model

Two parts: the MCP tool server, and below it [the agent](#the-agent) that uses it.

## The MCP tool server

The server gives an AI agent, or another MCP client, read-only evidence about a running system. The evidence itself is
untrusted: whoever can send a request to the shop can put text into its logs.

### What is protected
- The observed system: nothing here can change it.
- Secrets that end up in logs, traces or diffs.
- The boundary between roles, services and incidents.
- The audit log: which call was made, by whom, and how it ended.
- The answers of recorded incidents, which would make an evaluation worthless.

### Who might attack
| Attacker | Can do |
|---|---|
| Anyone who can reach the port | Send any bytes, open many connections |
| A client with a valid token | Call its tools with any arguments, as often as it likes |
| Someone who writes into the telemetry | Put instructions, fake evidence or invisible characters into logs, commits and diffs |
| A language model misled by that text | Ask for tools, services or incidents it should not see |

### Defences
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

### How it was tested
Before the server was merged, a separate automated review attacked the built container over HTTP with a real database:
forged tokens, contradicting headers, old protocol versions, injections, floods, cancelled calls and a stopped database.
No call ran without an audit row, and no secret or forbidden tool leaked. The attacks did find two ways to take the
server down without a token, silent connections and requests sent without waiting for answers. Both are fixed, were
attacked again and have tests.

### Known limits
- **Prompt injection is reduced, not solved.** The marker helps only if the model respects it. Tools that change
  something will need a person's approval, whatever the model says.
- Free text of a visible service can mention a hidden one, so a role that must not learn about a service should not read
  the logs of its callers.
- The audit log holds tool calls. Rejected tokens and requests for the tool list are not in it, and calls over the rate
  limit leave one row per minute and subject. Once `scripts/setup_database_logins.py` was run, the
  server's own database login can only add rows and fill in outcomes. Before that it is the owner and could remove the triggers.
- Both roles that ship today may see every service of the demo shop, so hiding services has no effect there yet.
- There is no TLS. The server is meant for the local machine or behind a proxy that adds it.
- A token can't be revoked before it expires.
- **The compose stack is a local demo, not a production network.** Separate compose networks hide names, not
  addresses: on Docker Desktop a container can still reach published host ports and the addresses of other networks. So
  the shop could connect to the tool server and, while the password of a fresh checkout is in use, to its database and
  forge audit rows. The token protects the tools and the set-up of the logins the database; a real deployment also
  needs its own network.
- The files with the passwords of the logins lie side by side on the laptop, in a folder that other accounts cannot open
  (the set-up refuses one that they can). Every program of the user, and every administrator, can read them all, so the
  logins separate the containers from each other, not native processes. Whoever may write to the folder above can still
  put another one in its place, which stops the processes but opens nothing.
- Many subjects with valid tokens can together take all places for calls. Tokens are given out by the operator.
- A client that keeps reconnecting can fill the connection limit for up to ten seconds at a time.
- The rate limit lives in the process: a second instance would have its own.
- If the database stops while a tool runs, the answer is still returned and its outcome is missing from the audit log.
- Masking knows common key formats and passwords in addresses. A secret in another form passes.
- A coding agent on the developer's own machine can read the repository, including the answers of practice incidents.

## The agent
The agent reads evidence that anyone who reaches the shop can write into, and sends it to a language model.

### What holds
| Threat | Defence |
|---|---|
| Instructions inside logs, commits or diffs | Evidence goes to the model as quoted lines inside a block marked as data and never instructions |
| Made-up or planted evidence ids | Only ids of answers that were really shown in that call are accepted |
| A model that asks for something it should not | Its checks are validated by code, and by the server again; what is refused is never sent and is named in the report |
| A redirected model call | Redirects are not followed, so the key is not sent on |
| Keys in stored data | A recording and the database keep listed fields only, never headers or error bodies |
| A replay that reaches out | It reads no key file and no provider key, and opens no connection |

### What does not hold
- **A model that believes a lie in a log can still report a wrong cause**, with a real but meaningless citation. A
  citation proves where a claim comes from, not that it is relevant. A person has to check the cause.
- The hashes in a recording catch accidents, not forgery: whoever can change the file can change them too.
- Much noise can push evidence out of the model's room. What was left out is named as missing, but it is not judged.
- The command-line process can read the private signing key. Keeping the key away from the agent is order in the code,
  not a security boundary.
- Two laptops share one provider quota without knowing it: each counts in its own database.
- Groq cannot repair very long answers, because the repair request then exceeds its input limit.
- **Logs, commit messages and code changes are sent to free model providers.** Use synthetic data only.

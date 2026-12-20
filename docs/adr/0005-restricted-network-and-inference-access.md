# ADR-0005 — Restrict network access to authorized inference

## Status

Proposed

## Date

2026-12-18, revised 2026-12-19

## Context

The initial experiments use remote models. Allowing the guest general internet access would also let it retrieve public PRs, install unrecorded dependencies or contact unrelated services.

## Decision

Default to denying outbound traffic. Permit the coding guest to request authorized inference through a trusted intermediary that supplies the real provider credential outside the guest. Restrict requests to the capabilities assigned to the experiment. Keep grading offline.

The intermediary is a LiteLLM proxy in its own microsandbox microVM (ADR-0003, ADR-0014). Every agent uses it, and it is the shared interface to providers.

- **Agent network.** Each agent microVM has a deny-all policy with one exception: TCP to the gateway port on the host (`host.microsandbox.internal`), where the gateway's port is published on `127.0.0.1`. It has no DNS.
- **Gateway network.** The gateway serves only the run's model, and its microVM may connect only to that model's `api_base` host. It gets DNS only if that host is a domain name. Its domain rules run in microsandbox's non-strict mode: the TLS SNI must match a name the gateway resolved through microsandbox's DNS. Strict mode would require TLS interception of the provider connection, so it drops the connection after the ClientHello. Non-strict mode is acceptable because only LiteLLM runs in the gateway. Domain fronting through a shared CDN is the residual risk. The agent microVM stays strict and has no domain rules. At start, `grade` checks DNS, TCP and TLS from the gateway to the model host, and checks that other destinations fail the TLS handshake.
- **Tokens.** Each attempt gets its own random token, valid only for the attempt's model, until an expiry, and within optional request and cost limits. The token reaches the guest only through the agent's gateway settings. The gateway stores only its sha256. The orchestrator revokes it when the attempt ends.
- **Gateway hooks.**
  - Accept inference routes only, and refuse administration and pass-through routes for every token.
  - Refuse ungranted models and provider-side tools, on every provider. Types are matched by prefix, so dated versions (Anthropic's `web_search_20260318`, `code_execution_20260521`, `mcp_toolset`; OpenAI's `web_search_preview`, `computer_use_preview`) and provider-prefixed ones (`openrouter:web_search`) are covered. Anthropic's advisor tool is refused too, because it runs another model. Client-side tools (functions, Anthropic's bash and text editor, Codex's shell and patch tools) run in the agent microVM and are allowed.
  - Refuse request fields that reach outside the request:
    - provider-side search without a tool: `web_search_options`, OpenRouter `plugins`;
    - `extra_body`, which LiteLLM forwards unchecked;
    - another model: `fallbacks`, Anthropic's and LiteLLM's;
    - configuration stored at the provider: Anthropic `mcp_servers` and `container`, OpenAI's stored `prompt`;
    - client-side routing and credentials: `api_base`, `base_url`, `api_key`, `user_config`.
  - Refuse content the provider would fetch: Anthropic blocks with a URL `source`, an `image_url` that is not a `data:` URL, and a Responses `file_url`. Such a fetch could download the upstream fix, or carry data out in its query string. Inline content stays allowed, and the agent's own tool-call arguments are not inspected.
  - The provider model comes only from `gateway.toml`, so an agent cannot pick a search variant such as OpenRouter's `:online`.
  - Record one usage line per call for the attempt.
- **Provider keys** are read from the orchestrator's environment and passed only to the gateway process. Only the run's model's key is required and passed, so a harness needs only its own provider's key; no aggregator such as OpenRouter is required. Keys are never written to the image, the repository or a guest.
- **Guest-side check.** Before an agent runs, the orchestrator checks from inside the guest:
  - the gateway answers the token;
  - an unknown token and an admin route are refused;
  - the model source, provider hosts and a public address cannot be reached directly;
  - public DNS does not resolve.

## Rationale

Provider access is a capability that can affect both cost and correctness. An allowed provider may offer hosted search or remote tools that reach outside the benchmark.

## Alternatives considered

Reject placing a real provider key in the guest or relying solely on agent settings and a provider hostname.

microsandbox's destination-bound secrets keep the key out of the guest. They cannot enforce models, refuse tools or record per-request usage, so they are not enough on their own; they may later keep the key out of the gateway microVM as well.

LiteLLM's built-in virtual keys were rejected because they need a Postgres database. A small custom-auth hook with a token file serves one local run.

Bifrost is the fallback gateway if LiteLLM fails the acceptance tests. A custom proxy is considered only after both.

## Consequences

### Benefits

The framework can account for inference independently and compare configurations under controlled connectivity.

### Costs and limitations

Clients may require streaming, auxiliary models or additional API calls. Claude Code's background calls are routed to the attempt's model through its model environment variables. Agents must also be configured not to request provider-side tools: Codex adds `web_search` to every request unless its config sets `web_search = "disabled"`, and the gateway then refuses the whole request. Claude Code's settings deny its `WebSearch` and `WebFetch` tools. Restricted connectivity can expose compatibility problems. Authorized prompts may send repository content to the provider.

Models are served by the provider named in `gateway.toml`: Anthropic's and OpenAI's own APIs (`claude-opus-5-5` for Claude Code, `gpt-6.2-astra` for Codex), OpenRouter (the default, `glm-5.3-flash`, and others), or the LAN Ollama model. The Ollama server (16 GB) ran out of memory at about 20k tokens of context. Plain HTTP is accepted only to this Mac or a private IP address. When the provider speaks another API than the agent, such as Claude Code on OpenRouter, LiteLLM translates it, which may change agent behaviour compared with the agent on its own provider. Claude Code on Anthropic and Codex on OpenAI are not translated.

LiteLLM's 2026 supply-chain compromises make the gateway the most sensitive dependency (ADR-0014).

## Security and evaluation integrity

Verify denial of direct egress, unauthorized DNS and host access, gateway administration and unapproved provider-side tools. A failed gateway must not open a direct route. An agent able to request inference can consume its assigned budget even without seeing a key.

## Open questions

The first run with Codex 0.179.0 on 2026-12-19 confirmed the following from inside the agent guest:

- `host.microsandbox.internal` resolves without DNS, to an IPv6 address on the sandbox network.
- The gateway port published on the host's 127.0.0.1 is reachable through the host-group rule.
- A direct connection to the LAN model server, or to a public address, is refused.
- Public DNS does not resolve.
- Unknown tokens get 401 and admin routes get 403.
- A Responses API request through the gateway to the Ollama model succeeds.

Not yet checked: a scan of other host ports, Claude Code's `/v1/messages` path, and streaming.

How will retries, caching and streaming metrics be handled? Should the gateway record full request and response bodies, given that they contain repository content? Usage counters are in memory and reset if the gateway restarts.

## Related decisions

- [ADR-0003 — Isolate attempts in disposable microVMs](0003-disposable-microvm-isolation.md)
- [ADR-0006 — Observe agent execution and tool calls](0006-agent-execution-observability.md)
- [ADR-0014 — Select and reassess third-party components](0014-third-party-component-selection.md)

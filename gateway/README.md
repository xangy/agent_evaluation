# Inference gateway

Agents never hold a provider key. Every agent microVM gets one network route, to
LiteLLM running in its own microVM, and a token valid for that attempt only
(ADR-0005).

```
agent microVM ──http──▶ host.microsandbox.internal:4000 ──▶ gateway microVM ──▶ the run's provider
 (token only)            (published on the Mac's 127.0.0.1)   (key, LiteLLM)     (Anthropic, OpenAI,
                                                                                   OpenRouter or Ollama)
```

| File | Purpose |
| --- | --- |
| `gateway.toml` | Models a harness may use, which provider serves each, and which shell variable holds its key. Read by `grade`. |
| `Containerfile` | Gateway image: `python:3.12.16-slim-trixie` + LiteLLM from `requirements.lock` + `eval_gateway.py`. No configuration or keys. |
| `requirements.in`, `requirements.lock` | LiteLLM 1.113.2 and its dependencies, exact versions with hashes. |
| `eval_gateway.py` | LiteLLM hooks: per-attempt token check, inference-only routes, model grant, no provider-side tools, fields or URL-fetched content (ADR-0005), one JSONL record per call. |

## What `grade` does

1. Builds `localhost/inference-gateway:litellm-<version>-<content hash>` with Podman and loads it into microsandbox.
2. Creates the `inference-gateway` microVM. It may connect only to the `api_base` host of the run's model (this Mac, a private IP address, or a domain), with DNS only if that host is a domain. Its port is published on `127.0.0.1`.
3. Writes `config.yaml` (generated from `gateway.toml`, with the run's model only) and an empty `tokens.json`. It then starts `litellm` as the `gateway` user. The run's model's key is read from `grade`'s environment and passed to that process only; other providers' keys are neither required nor passed.
4. For each task:
   - It issues a token for the attempt. `tokens.json` stores only the token's sha256, the attempt id, the model and the expiry.
   - It creates the agent microVM with egress only to the gateway port, and no DNS.
   - From inside that microVM, it checks:
     - the gateway answers the token and lists the model;
     - an unknown token and an admin route are refused;
     - no model server in `gateway.toml` (Anthropic, OpenAI, OpenRouter, Ollama), nor `1.1.1.1`, can be reached directly;
     - public DNS does not resolve.
   - `--smoke` also sends one tiny request in the agent's API: `/v1/messages` for Claude Code, `/v1/responses` for Codex, `/v1/chat/completions` for OpenCode.
   - It then revokes the token and copies the inference log to `var/attempts/<attempt>/inference.jsonl`.
5. Destroys the gateway after the last task.

## Models

`grade --model` picks a model from `gateway.toml`; without it, `grade` uses the agent definition's `model`, then the default, `glm-5.3-flash`. Export only the key of the model you use.

| Name | Served by | Key | Cost |
| --- | --- | --- | --- |
| `claude-opus-5-5` | Anthropic's API, `anthropic/claude-opus-5-5`. Used by `agents/claude-code-anthropic.toml` | `ANTHROPIC_API_KEY` | About $4 per million input tokens ($0.20 cached) and $20 per million output tokens. |
| `gpt-6.2-astra` | OpenAI's API, `openai/gpt-6.2-astra`. Used by `agents/codex-openai.toml` | `OPENAI_API_KEY` | About $8 per million input tokens ($0.40 cached) and $40 per million output tokens. A Codex attempt here used 1–4.5 million input tokens and 20–80 k output, so roughly $1–7 per task. |
| `openrouter-gpt-6.2-astra` | OpenRouter, `openai/gpt-6.2-astra` (snapshot `openai/gpt-6.2-astra-20261117`). Used by `agents/codex-gpt-6-2-astra.toml` | `OPENROUTER_API_KEY` | As above, from the account's credits. |
| `glm-5.3-flash` | OpenRouter, `z-ai/glm-5.3-flash`. OpenRouter has no dated id for it; the snapshot is `z-ai/glm-5.3-flash-20260826` | `OPENROUTER_API_KEY` | About $0.04 per million input and $0.18 per million output tokens. |
| `deepseek-v4-flash` | OpenRouter, `deepseek/deepseek-v4-flash-0731` (a dated id, so the model does not change between runs) | `OPENROUTER_API_KEY` | $0.06 per million input and $0.18 per million output tokens. An attempt can send 1–4 million input tokens. |
| `glm-5.3-free` | OpenRouter, `z-ai/glm-5.3:free` | `OPENROUTER_API_KEY` | Free. 20 requests a minute; 1,000 a day once $10 of credits have been bought (50 otherwise). Free providers may log or train on prompts, depending on the account's privacy settings. |
| `local-coder` | Ollama at `http://192.168.1.37:11434` | none | Free. On a 16 GB machine it ran out of memory at about 20k tokens of context, which is too small for these agents. |

**Keys.** Use a key made for this project, with a spending limit at the provider, and delete it when done. Keys are read from the shell that runs `grade`. They are never written to the repository, the images, the agent microVM or the run records.

**Providers' own APIs.** Anthropic (`api.anthropic.com`) and OpenAI (`api.openai.com`) are called directly with their own keys; OpenRouter is not involved.

**OpenRouter.** The gateway microVM may connect to `openrouter.ai:443` and use DNS. OpenRouter checks the worst case (maximum output × price) against the remaining credits before each call, so an expensive model can fail with "maximum cost exceeds your available credits" even when a typical call would fit.

**Cost records.** LiteLLM's built-in price table may not know a new model, so `response_cost` in `inference.jsonl` can be 0. The provider's dashboard shows the real spend.

**Translation.** LiteLLM serves each agent's API (Claude Code's `/v1/messages`, Codex's `/v1/responses`, OpenCode's `/v1/chat/completions`) and translates it when the provider speaks another. Claude Code on Anthropic and Codex on OpenAI are not translated. Translated runs, such as Claude Code on OpenRouter, may not behave exactly like the same agent on its own provider.

**Ollama.** That computer's Ollama must listen on its network address (`OLLAMA_HOST=0.0.0.0:11434`). To serve Ollama from this Mac instead, use `api_base = "http://host.microsandbox.internal:11434"`.

## Adding a model or provider

Add a `[[models]]` entry:

```toml
[[models]]
name = "my-model"                       # what --model and an agent's `model` use
litellm_model = "anthropic/claude-opus-5-5"   # LiteLLM's provider/model
api_base = "https://api.anthropic.com"  # the only host the gateway may reach for it
api_key_env = "ANTHROPIC_API_KEY"       # the shell variable with its key; omit for a local model
```

Then export that variable and run `grade --model my-model`, or set `model = "my-model"` in an agent definition. `grade` refuses to start if the key is missing. Editing `gateway.toml` does not rebuild the gateway image; the configuration is written into the microVM at start.

## Upgrading LiteLLM

LiteLLM's PyPI releases were compromised twice in 2026 (1.82.7/1.82.8 in March, 1.107.0 in October). Upgrade deliberately:

1. Pick a release at least a week old with no open advisory.
2. Change `requirements.in`.
3. Regenerate the lock, with the `--exclude-newer` date before the pick date:

```sh
uv pip compile gateway/requirements.in --generate-hashes --python-version 3.12 \
  --python-platform aarch64-manylinux_2_28 --exclude-newer 2026-12-12T00:00:00Z \
  --no-header -o gateway/requirements.lock
```

The image tag changes with the lock, so the next `grade` rebuilds it.

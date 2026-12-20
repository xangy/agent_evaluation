# Inference gateway

Agents never hold a provider key. Every agent microVM gets one network route, to
LiteLLM running in its own microVM, and a token valid for that attempt only
(ADR-0005).

```
agent microVM ──http──▶ host.microsandbox.internal:4000 ──▶ gateway microVM ──▶ OpenRouter / Ollama
 (token only)            (published on the Mac's 127.0.0.1)   (keys, LiteLLM)
```

| File | Purpose |
| --- | --- |
| `gateway.toml` | Models agents may request, where they are served, and which shell variable holds each key. Read by `grade`. |
| `Containerfile` | Gateway image: `python:3.12.16-slim-trixie` + LiteLLM from `requirements.lock` + `eval_gateway.py`. No configuration or keys. |
| `requirements.in`, `requirements.lock` | LiteLLM 1.113.2 and its dependencies, exact versions with hashes. |
| `eval_gateway.py` | LiteLLM hooks: per-attempt token check, inference-only routes, model grant, no provider-side tools, one JSONL record per call. |

## What `grade` does

1. Builds `localhost/inference-gateway:litellm-<version>-<content hash>` with Podman and loads it into microsandbox.
2. Creates the `inference-gateway` microVM. It may connect only to the `api_base` hosts in `gateway.toml` (this Mac, a private IP address, or a domain), with DNS only if one of them is a domain. Its port is published on `127.0.0.1`.
3. Writes `config.yaml` (generated from `gateway.toml`) and an empty `tokens.json`. It then starts `litellm` as the `gateway` user. Provider keys are read from `grade`'s environment and passed to that process only.
4. For each task:
   - It issues a token for the attempt. `tokens.json` stores only the token's sha256, the attempt id, the model and the expiry.
   - It creates the agent microVM with egress only to the gateway port, and no DNS.
   - From inside that microVM, it checks:
     - the gateway answers the token and lists the model;
     - an unknown token and an admin route are refused;
     - model servers (OpenRouter, Ollama) and `1.1.1.1` cannot be reached directly;
     - public DNS does not resolve.
   - `--smoke` also sends one tiny request in the agent's API: `/v1/messages` for Claude Code, `/v1/responses` for Codex, `/v1/chat/completions` for OpenCode.
   - It then revokes the token and copies the inference log to `var/attempts/<attempt>/inference.jsonl`.
5. Destroys the gateway after the last task.

## Models

`gateway.toml` has five models. `grade --model` picks one; without it, the agent definition's `model`, then the default, `glm-5.3-flash`.

| Name | Served by | Cost |
| --- | --- | --- |
| `gpt-6.2-astra` | OpenRouter, `openai/gpt-6.2-astra`. No dated id; the snapshot is `openai/gpt-6.2-astra-20261117`. Used by `agents/codex-gpt-6-2-astra.toml` | About $8 per million input tokens ($0.40 cached) and $40 per million output tokens. A Codex attempt here used 1–4.5 million input tokens and 20–80 k output, so roughly $1–7 per task. |
| `glm-5.3-flash` | OpenRouter, `z-ai/glm-5.3-flash`. OpenRouter has no dated id for it; the snapshot is `z-ai/glm-5.3-flash-20260826` | About $0.04 per million input and $0.18 per million output tokens, from the account's credits. |
| `deepseek-v4-flash` | OpenRouter, `deepseek/deepseek-v4-flash-0731` (a dated id, so the model does not change between runs) | $0.06 per million input and $0.18 per million output tokens, from the account's credits. An attempt can send 1–4 million input tokens. |
| `glm-5.3-free` | OpenRouter, `z-ai/glm-5.3:free` | Free. 20 requests a minute; 1,000 a day once $10 of credits have been bought (50 otherwise). Free providers may log or train on prompts, depending on the account's privacy settings. |
| `local-coder` | Ollama at `http://192.168.1.37:11434` | Free. On a 16 GB machine it ran out of memory at about 20k tokens of context, which is too small for these agents. |

**OpenRouter.**
- Export `OPENROUTER_API_KEY` in the shell that runs `grade`. Use a key made for this project, with a credit limit, and delete it when done.
- The gateway microVM may connect to `openrouter.ai:443` and use DNS. Agent microVMs still reach only the gateway.
- LiteLLM's built-in price table may not know every OpenRouter model, so `response_cost` in `inference.jsonl` can be 0. OpenRouter's dashboard shows the real spend.

**Translation.** LiteLLM translates each agent's API to the provider's chat API: Claude Code's `/v1/messages`, Codex's `/v1/responses` and OpenCode's `/v1/chat/completions`. Results are fine for checking the pipeline. Translated runs may not behave exactly like the same agent on its own provider.

**Ollama.** That computer's Ollama must listen on its network address (`OLLAMA_HOST=0.0.0.0:11434`). To serve Ollama from this Mac instead, use `api_base = "http://host.microsandbox.internal:11434"`.

## Hosted providers

Add a `[[models]]` entry with `api_key_env`, then export that variable in the shell that runs `grade`. `grade` refuses to start if one is missing.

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

# ADR-0010: an Anthropic provider style for the language-model role

Status: decided for v1, owner may change · Date: 2026-12-17

## Context
The owner wants an Anthropic provider. The harness speaks one wire style today (`openai`): the language-model
provider builds PydanticAI's OpenAI chat model over an OpenAI-compatible endpoint. PydanticAI's `anthropic`
extra adds the `anthropic` package (the Anthropic SDK), which its Anthropic model and provider wrap.

## Decision
- `[providers.*]` gains a `style` field, `openai` or `anthropic`, defaulting to `openai` when absent, so every
  existing `harness.toml` reads as before. Both the language-model and decision tables accept and validate it.
- With `style = "anthropic"` the language-model role builds PydanticAI's `AnthropicModel` over its
  `AnthropicProvider` instead: base URL from the config, key read from the credential store by the shared HTTP
  auth hook at send time (placed in the `x-api-key` header, never held by the SDK client), the same transport,
  timeout and sensitive-value redaction, and `max_output_tokens` as the model settings' `max_tokens`. Errors map
  to the same `ProviderError` codes as the OpenAI style.
- The decision role accepts the style but its wire format is not built for any style (gap J-G1, spike S-07);
  runs use the scripted and rule-based decision points until it is.

## Consequences
- One new dependency: the `anthropic` SDK (2.22.0), pulled in by `pydantic-ai-slim[anthropic,openai]`.
  Its installed metadata (`License` in the distribution metadata) states Apache-2.0.
- Reversible: removing the extra and the `anthropic` branch returns the harness to the OpenAI style only.

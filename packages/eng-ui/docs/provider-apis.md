# Provider API facts for lane 18 (read 2026-12-17 from each provider's current docs; sources named)

Use these for presets, model listing and reasoning effort. Where a fact is "not found", do not invent it: offer
nothing or the documented levels, and let a provider's refusal come back in words.

## Anthropic (style "anthropic")
- Docs: https://platform.claude.com/docs/en/api/models-list, .../build-with-claude/extended-thinking,
  .../api/openai-sdk.
- Base URL https://api.anthropic.com (the harness's anthropic style strips a trailing /v1); auth header `x-api-key`
  (the harness already sets it from the credential store); `anthropic-version` header (the harness already sends one).
- List models: `GET /v1/models`, query `limit` (1..1000, default 20), `after_id`/`before_id` cursors, response
  `{data, first_id, has_more, last_id}`. Per model: `id`, `display_name`, `created_at`, `lifecycle`
  (active/deprecated/retired), `max_input_tokens`, `max_tokens`, `capabilities`.
- Reported per model: `capabilities.thinking` {supported, types{adaptive, enabled, ...}} and `capabilities.effort`
  {supported, low, medium, high, xhigh, max} (each a {supported: bool} object). So levels ARE reported per model.
- Requesting effort (current): `"thinking": {"type": "adaptive"}` with `"output_config": {"effort": "<level>"}`.
  Legacy manual thinking (`{"type": "enabled", "budget_tokens": N}`, min 1024, below max_tokens) is rejected by newer
  models (400); do not use it.
- `max_tokens` per model can fill the language-model role's `max_output_tokens` default (the engineer can change it).
- Sampling parameters removed: omit `temperature`, `top_p` and `top_k` (current models refuse them with a 400) — https://platform.claude.com/docs/en/models/opus-5-5/migration-guide

## OpenAI (style "openai")
- Docs: https://developers.openai.com/api/reference/resources/models/methods/list, .../docs/guides/reasoning.
- Base URL https://api.openai.com/v1; `Authorization: Bearer <key>`.
- List: `GET /models` -> `{object: "list", data: [{id, object, created, owned_by, shutdown_date}]}`.
- Levels per model: NOT reported. Request: `reasoning_effort` (Chat Completions). Documented values, model-dependent:
  none, minimal, low, medium, high, xhigh, max; an unsupported value returns 400.

## OpenRouter (style "openai")
- Docs: https://openrouter.ai/docs/api-reference/list-available-models, .../use-cases/reasoning-tokens.
- Base URL https://openrouter.ai/api/v1; `Authorization: Bearer <key>`.
- List the key's models: `GET /api/v1/models/user` (auth required) -> `{data: [Model]}`; Model has `id`, `name`,
  `created`, `context_length`, `supported_parameters` (array), and an optional `reasoning` object:
  `supported_efforts` (array, or null meaning all gateway values), `default_effort`, `default_enabled`, `mandatory`.
- Levels ARE reported (supported_efforts). Request: `reasoning: {effort: "<level>"}`; gateway values max, xhigh, high,
  medium, low, minimal, none.

## DeepSeek (style "openai")
- Docs: https://api-docs.deepseek.com/, .../api/list-models, .../guides/thinking_mode/.
- Base URL https://api.deepseek.com; `Authorization: Bearer <key>`.
- List: `GET /models` -> `{object, data: [{id, name, context_window, max_output_tokens, effort: {supported_levels,
  default_level}, ...}]}`; `effort` may be omitted.
- Levels ARE reported (effort.supported_levels; `none` turns thinking off and is not in the list). Request:
  `reasoning_effort` (low/high/max as reported).

## Google Gemini (style "openai", compatibility layer)
- Docs: https://aistudio.google.com/docs/openai, .../api-reference/models, .../docs/thinking.
- Base URL https://generativelanguage.googleapis.com/v1beta/openai/ ; `Authorization: Bearer <key>`.
- List via compatibility layer: `GET <base>/models` (only `id` documented). Native list `GET /v1beta/models` has a
  boolean `thinking` per model, no levels.
- Levels NOT reported per model. Request: `reasoning_effort` minimal/low/medium/high/xhigh (mapping per model family;
  xhigh only on some models).

## xAI (style "openai")
- Docs: https://docs.grok.com/docs/api-reference, .../guides/reasoning, .../models.
- Base URL https://api.x.ai/v1; `Authorization: Bearer <key>`.
- A model-listing endpoint was NOT found in the current docs. Try `GET <base>/models` (OpenAI-compatible); if it is
  refused, say so in words and let the engineer type the model id.
- Levels NOT reported. Request: `reasoning_effort` (none/low/medium/high/xhigh, model-dependent; 400 otherwise).

## Mistral (style "openai")
- Docs: https://docs.mistral.ai/api/endpoint/models, .../capabilities/reasoning/.
- Base URL https://api.mistral.ai/v1; `Authorization: Bearer <key>`.
- List: `GET /v1/models` -> `{object, data: [{id, name, capabilities: {..., reasoning: bool, completion_chat: bool},
  ...}]}`. Only a boolean `capabilities.reasoning`; levels NOT reported. Request: `reasoning_effort`
  (model-dependent: e.g. low/medium/high, or high/none).

## Groq (style "openai")
- Docs: https://console.groq.com/docs/api-reference#models-list, .../docs/reasoning.
- Base URL https://api.groq.com/openai/v1; `Authorization: Bearer <key>`.
- List: `GET /models` -> `{object, data: [{id, owned_by, active, context_window, ...}]}`; levels NOT reported.
  Request: `reasoning_effort` (none, default, minimal, low, medium, high, xhigh, max; model-dependent; 400 otherwise).

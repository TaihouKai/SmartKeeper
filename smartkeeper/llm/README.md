# `llm`

`LLMClient` 及其实现。

- 依赖：`contracts`（Anthropic SDK、OpenAI SDK）
- `AnthropicLLM`：Messages API，流式请求；`allow_search` 时带 `web_search_20260209` 服务端工具，搜索的查询词和网址进 `LLMResult.searches`；`pause_turn` 自动续上；默认开启服务端拒答回退（`fallbacks="default"`，beta `server-side-fallback-2026-07-01`），可用 `server_fallback=False` 关闭。
- `OpenAIResponsesLLM`：OpenAI Responses API；`allow_search` 时带 `web_search` 工具，搜索记录进 `LLMResult.searches`。provider=`openai` 时默认能联网；兼容服务配置了开启搜索时也用它。
- `OpenAICompatLLM`：OpenAI 兼容接口（Chat Completions），不联网。
- `FakeLLM`：测试用，按用途交给处理函数或弹出预置响应；记录全部调用。
- `RecordingLLM` + `SqlLLMCallLog`：把每次调用写进 `llm_call` 表（prompt、响应、搜索记录、token、耗时、是否校验通过）。
- `SqlLLMProfiles`：`llm_profile` 表，管理员建的几套模型选择（`LLMProfile`：裁定用哪个实现和模型、其余调用用哪个），开局时选一套。
- 不依赖提供方的结构化输出，JSON 一律由调用方在本地校验。
- 单独测试：`uv run pytest tests/llm`（不联网）；真模型测试标 `live`。
- `quick=True`：直接作答，不先思考（叙事内核说 `thinking: 'off'` 的小请求）。`OpenAICompatLLM` 发 DeepSeek 的 `thinking: {type: disabled}` 和温度 0；`OpenAIResponsesLLM` 用很低的推理档（`low`、`minimal`、`none` 依次试，被拒的跳过，试出来的按模型记住，都不认就不带；不先用 `none`：gpt-6-luna 在 `none` 档读设定漏得多）；`AnthropicLLM` 关掉思考。`max_tokens` 是这次的输出上限（含思考）。
- 各实现把命中提示缓存的输入 token 记进 `LLMResult.cached_input_tokens`（`llm_call` 里也有这一列）；OpenAI Responses 的请求带按局的 `prompt_cache_key`。

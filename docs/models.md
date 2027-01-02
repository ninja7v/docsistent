# Choosing a model

**Your document text is sent to the backend you choose with `--backend`.**
Without the option (`auto`), docsistent uses Claude and never picks another provider by itself.

Accuracy depends a lot on the model, and has mostly been measured with Claude. A small model can miss half of what Claude finds.
Run the [benchmark](results.md) with yours before you rely on it; results are welcome as an [issue](https://github.com/ninja7v/docsistent/issues).

## Coding tools

They use the login you already have:

| Backend | Uses | Needs |
|---|---|---|
| `antigravity` | Antigravity login | the `agy` command |
| `cli` | Claude Code login | the `claude` command (on Windows the native version, not the npm one) |
| `codex` | Codex login | the `codex` command |
| `copilot` | GitHub Copilot subscription | the `copilot` command (Copilot CLI) |
| `gemini-cli` | Gemini CLI login | the `gemini` command |
| `grok-build` | Grok Build login | the `grok` command |
| `hermes-agent` | any model set up in Hermes Agent | the `hermes` command, version 1 (the PyPI package is too old) |
| `kimi-code` | Kimi Code login | the `kimi` command |
| `openclaw` | any model set up in OpenClaw | the `openclaw` command |
| `opencode` | any provider set up in OpenCode | the `opencode` command, version 1 or 2 |

## APIs

They need a key:

| Backend | Uses | Needs |
|---|---|---|
| `api` | Claude API | `ANTHROPIC_API_KEY` and `uv tool install "docsistent[api]"` |
| `deepseek` | DeepSeek API | `DEEPSEEK_API_KEY` and `--model` |
| `gemini` | Gemini API | `GEMINI_API_KEY` and `--model` |
| `kimi` | Kimi API (Moonshot AI) | `MOONSHOT_API_KEY` and `--model` |
| `meta` | Meta Model API | `MODEL_API_KEY` and `--model` |
| `minimax` | MiniMax API | `MINIMAX_API_KEY` and `--model` |
| `mistral` | Mistral API | `MISTRAL_API_KEY` and `--model` |
| `openai` | OpenAI API | `OPENAI_API_KEY` and `--model` |
| `openrouter` | OpenRouter | `OPENROUTER_API_KEY` and `--model` |
| `qwen` | Qwen on Alibaba Cloud Model Studio | `DASHSCOPE_API_KEY`, `--model`, and `--base-url` with the address of your workspace |
| `stepfun` | StepFun API | `STEPFUN_API_KEY` and `--model` |
| `xai` | xAI API | `XAI_API_KEY` and `--model` |
| `xiaomi` | Xiaomi MiMo API | `MIMO_API_KEY` and `--model` |
| `zai` | Z.ai API (GLM) | `ZAI_API_KEY` and `--model` |

```sh
docsistent docs/ --backend deepseek --model deepseek-v4-pro   # with DEEPSEEK_API_KEY set
```

## Your own server

| Backend | Uses | Needs |
|---|---|---|
| `ollama` | local models | a running Ollama and `--model` |
| `openai-compatible` | [llama.cpp](#local-models-with-llamacpp), and any other server with the OpenAI chat format | `--base-url`, `--model`, and `DOCSISTENT_API_KEY` if it wants a key |

## Local models with llama.cpp

Start `llama-server` of [llama.cpp](https://github.com/ggml-org/llama.cpp) with a GGUF model, from Hugging Face or from a file (`-m model.gguf`), and give docsistent its address:

```sh
llama-server -hf ggml-org/gemma-4-E4B-it-GGUF:Q4_0 -c 32768
docsistent docs/ --backend openai-compatible --base-url http://127.0.0.1:8080/v1 --model local
```

Docsistent asks the server for the size of the model and its context, and chooses `--small-model` and `--batch-chars` from that.
The name in `--model` can be anything if the server has only one model.

Which model to take:

| File | Size | For |
|---|---|---|
| Gemma 4 E2B, `Q4_0` | 2.8 GB | trying it out on 4 GB of graphics memory; misses about half of the contradictions |
| Gemma 4 E4B, `Q4_0` | 4.6 GB | 8 GB of graphics memory |
| the largest model that fits, in 4 bits | | everything else; from 15 billion parameters on it reads long texts at once |

- Only E2B was measured (see [what the solver adds](results.md#on-mistakes-that-were-not-made-for-it)), with Ollama. The rest follows the usual rule that a larger model in 4 bits is better than a smaller one in 8 bits.
- E2B wrote 48 tokens per second in `Q4_0` and 31 in `Q8_0` on a card with 4 GB. Whether `Q8_0` finds more was not measured.
- Give the server a context (`-c`) of at least 16384 tokens, and more for models that read long texts: 131072 is enough for 180,000 characters at once.
  A text that is too long is refused with an error, not cut.

## Good to know

### Claude

- `--model claude-sonnet-5-6` reads with one cheaper model instead of two.
  On [articles with known contradictions](results.md#on-mistakes-that-were-not-made-for-it) it found 20 of 25 for $1.55, where the default found 23 and 24 for about $3.50.
- Claude Opus 5.6, the default with Claude, needs 30-day data retention; choose another with `--model`.

### Coding agents

- If you let a coding agent run docsistent, tell it which backend it may use.
  An agent that reached the limit of one service once went on with an API key it found in the environment, for $16.
  Docsistent now refuses large checks with a key without `--accept-cost` and tells programs to ask you first, but it cannot know who types the command.
- Coding agents run with their own tools switched off or blocked, because documents are untrusted text.
  This was checked with the real programs, but an update of an agent can change it.
- Several of these programs replace `@path` in a text by the content of that file, so a document could have sent your files to the provider.
  Docsistent therefore sends them a look-alike character (U+FF20) instead of `@`, and changes it back in the answers.
- The free models of OpenCode refuse requests from docsistent, so set up a provider of your own there.
- Plugins that you installed in an agent can add their own text to every request.
- Codex, Gemini CLI, OpenCode and Grok Build still read your personal instruction files, such as `AGENTS.md` or `GEMINI.md`.
- Some agents keep a local history of the documents they were sent.
- Copilot adds its own long instructions to every request, including one to be brief, so it may report less.
- Antigravity accepts less text at once, so docsistent reads in smaller parts.
  Lower `--batch-chars` for documents in scripts such as Chinese or Cyrillic.
- OpenClaw answers one question at a time, so a check takes longer.
  It accepts 1 MiB at once; lower `--batch-chars` for documents in scripts such as Chinese or Cyrillic.
- Hermes Agent leaves a background process running after the check.

### Local models

- With Ollama, docsistent asks for as much context as each text needs, whatever your Ollama settings say.
  More context takes more memory; lower `--batch-chars` if the model does not load.
- Very small local models miss most mistakes, so an empty report from them means little.
  On a PC with a 4 GB graphics card and 16 GB of memory, Gemma 4 E2B found 2 of the 9 errors in the httpx [benchmark](results.md) in 16 minutes.
  Gemma 4 E4B did better on three short pages, but was slower, and the benchmark had to be stopped because memory ran low.
- Other local servers may cut long texts without saying so.
  Docsistent stops when the server reports far fewer tokens than were sent, but cannot notice a small cut.

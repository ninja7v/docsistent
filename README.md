# <img src="https://raw.githubusercontent.com/ninja7v/docsistent/main/docs/logo.svg" alt="" width="40" height="40" align="top"> Docsistent

**One page says the default port is 26379. Another says 26739. Docsistent finds both, and shows you the lines.**

Documentation grows page by page, and its pages slowly stop agreeing with each other.
Docsistent reads them all together and reports:

- ❌ statements that contradict each other, such as different defaults
- 🧩 rules that forget a case
- ❓ sentences that could mislead a reader
- 🔗 links that go nowhere

Here it catches a typo that we planted in a copy of the [Redis documentation](https://redis.io/docs/latest/operate/oss_and_stack/management/sentinel/):

```
❌ CONTRADICTION [🟠 medium] Default Sentinel TCP port given as both 26379 and 26739
  📄 sentinel.md:77
      75 | However **it is mandatory** to use a configuration file when running Sentinel, as this file ...
    > 77 | Sentinels by default run **listening for connections to TCP port 26379**, so
         | ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
      78 | for Sentinels to work, port 26379 of your servers **must be open** to receive
  📄 sentinel.md:602
      600 | notifications, and change the Sentinel configuration at run time.
    > 602 | By default Sentinel runs using TCP port 26739 (note that 6379 is the normal
          | ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
      603 | Redis port). Sentinels accept commands using the Redis protocol, so you can
  ...
  ✅ Basis: found by reading; supported by the solver: as translated, the statements conflict
```

## 🚀 Quick start

**1. Install it.** You need Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```sh
uv tool install docsistent
```

**2. Try it for free.** These two commands use no AI:

```sh
docsistent docs/ --mode links   # find broken links
docsistent docs/ --dry-run      # see what a full check would read, and roughly its cost
```

**3. Run the full check** with the AI you already use:

```sh
docsistent docs/ --backend cli   # Claude Code, with the login you already have
```

> ⚠️ **Before a full check**
> - The text of your documents is sent to the AI you choose, unless the model runs on your computer.
> - It costs money or uses up your plan. `--max-cost 2` stops at about $2.

## 🤖 Choose your AI

| You have | `--backend` |
|---|---|
| **A coding tool** | `cli` (Claude Code), `antigravity`, `codex`, `copilot`, `gemini-cli`, `grok-build`, `hermes-agent`, `kimi-code`, `openclaw`, `opencode` |
| **An API key** | `api` (Claude), `deepseek`, `gemini`, `kimi`, `meta`, `minimax`, `mistral`, `openai`, `openrouter`, `qwen`, `stepfun`, `xai`, `xiaomi`, `zai` |
| **A local model** | `ollama`, or `openai-compatible` for llama.cpp and other servers |

- APIs and local models also need `--model`, except `api`.
- Without `--backend` (or with `auto`), docsistent uses Claude and never another provider.
- The best settings for your model are chosen for you.
- Results depend a lot on the model, and were mostly measured with Claude.

👉 [Keys, setup and local models](https://github.com/ninja7v/docsistent/blob/main/docs/models.md)

## 📄 What it reads

| Kind | Formats |
|---|---|
| 📝 Text | Markdown, reStructuredText, AsciiDoc, LaTeX, plain text, HTML, web pages |
| 📕 Documents | PDF, Word (`.docx`), LibreOffice Writer (`.odt`) |
| 📽️ Presentations | PowerPoint (`.pptx`), LibreOffice Impress (`.odp`) |
| 📊 Tables | Excel (`.xlsx`, `.xlsm`), LibreOffice Calc (`.ods`), `.csv`, `.tsv` |
| 📧 Mails | `.eml`, Outlook (`.msg`), with their attachments |
| 🖼️ Pictures | charts, diagrams, screenshots and more, [with Claude](https://github.com/ninja7v/docsistent/blob/main/docs/pictures.md) |

👉 [What is read and left out in each format](https://github.com/ninja7v/docsistent/blob/main/docs/formats.md)

## 💻 Everyday commands

Add your `--backend` to each of them.

```sh
docsistent README.md https://example.com/docs/api   # files and web pages together
docsistent https://example.com/docs/ --crawl 30     # follow links in that folder
docsistent handbook/ specs/ manuals/*.pdf           # everything that should agree
docsistent docs/ --exclude "changelog*"             # leave files or folders out
docsistent docs/ --format md -o report.md           # also: json, sarif
docsistent docs/ --baseline accepted.json --update-baseline   # accept everything found now
docsistent docs/ --baseline accepted.json                     # report only what is new
```

- 💾 Answers are saved on your computer: an interrupted run resumes, and unchanged documents cost nothing.
- 📚 Large sets work too, up to thousands of documents. More than 10 large calls need your agreement.

👉 [All options](https://github.com/ninja7v/docsistent/blob/main/docs/options.md) · [Use it in GitHub Actions](https://github.com/ninja7v/docsistent/blob/main/docs/github-actions.md)

## 📋 Reading the report

| Verdict | Meaning |
|---|---|
| ❌ `CONTRADICTION` | The statements cannot all be true, or cannot all be followed. |
| 🧩 `GAP` | The text splits cases but forgets one, or covers it twice. |
| ❓ `AMBIGUOUS` | A sensible reading works, but a reader could be misled. |
| 🔗 `BROKEN LINK` | The link goes nowhere. |

- **Severity:** 🔴 `high`, 🟠 `medium` or 🟡 `low`, by how much a reader would suffer from it.
- **Lines:** `>` marks the lines of the finding, and `^^^^` the words that conflict.
- **Basis:** ✅ the solver supports the finding, 👀 look closer. A finding without support can still be right.

## 💡 How it works

![How docsistent works, in order: 1 load, 2 read, 3 merge, 4 judge, 5 prove, 6 report](https://raw.githubusercontent.com/ninja7v/docsistent/main/docs/workflow.svg)

An AI model finds and judges the problems. Where possible, a logic solver ([Z3](https://github.com/Z3Prover/z3)) checks them too.

👉 [Each step explained](https://github.com/ninja7v/docsistent/blob/main/docs/how-it-works.md)

## 🎯 How well it works

Measured on contradictions that other people had found, with the default Claude models:

| Documents | Result |
|---|---|
| 17 projects, just before a contradiction was corrected | 17 of 17 found |
| 14 of them, after the correction | 0 still reported |
| 25 Wikipedia articles with a known contradiction | 24, then 23 found in two runs |

These sets are small, so take the numbers as a hint.

👉 [All results, prices and false alarms](https://github.com/ninja7v/docsistent/blob/main/docs/results.md)

## 🚧 Limits

- **An empty report is not a proof.** Conflicts can be missed.
- **Solver support is evidence, not proof.** The translation to logic can be wrong.
- **Only documents are compared**, not the code. Consistent documentation can still be false.
- **Results can vary** from run to run.
- **Use it in folders you trust.** A repository can bring its own options and hide findings.

👉 [More limits](https://github.com/ninja7v/docsistent/blob/main/docs/how-it-works.md#limits)

## 🤝 Contributing

Ideas, bugs and results with other models are welcome as an [issue](https://github.com/ninja7v/docsistent/issues).
[CONTRIBUTING.md](https://github.com/ninja7v/docsistent/blob/main/CONTRIBUTING.md) explains the setup, tests and benchmarks.

## ⚖️ License

[MIT](https://github.com/ninja7v/docsistent/blob/main/LICENSE)

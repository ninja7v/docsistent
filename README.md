# Docsistent

**One page says the default port is 26379. Another says 26739. Docsistent finds both, and shows you the lines.**

Documentation grows page by page, and its pages slowly stop agreeing with each other.
Docsistent reads them all together and reports what does not fit: different defaults, rules that cannot all be followed, ranges that leave a value uncovered, links that go nowhere.

Here it reads the documentation of [Redis](https://redis.io/), a popular database, and catches a typo that we planted in a copy of its [Sentinel page](https://redis.io/docs/latest/operate/oss_and_stack/management/sentinel/) as a test:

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

Every finding shows the exact lines and what surrounds them, so you can check it yourself.

![How docsistent works, in order: 1 load, 2 read, 3 merge, 4 judge, 5 prove, 6 report](https://raw.githubusercontent.com/ninja7v/docsistent/main/docs/workflow.svg)

An AI model finds and judges the problems, and where possible a logic solver ([Z3](https://github.com/Z3Prover/z3)) checks them too.
[How it works](#how-it-works) explains each step.

## Quick start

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

| You have | Run |
|---|---|
| Claude Code | `docsistent docs/ --backend cli` |
| Codex | `docsistent docs/ --backend codex` |
| Copilot CLI | `docsistent docs/ --backend copilot` |
| Gemini CLI | `docsistent docs/ --backend gemini-cli` |
| Kimi Code | `docsistent docs/ --backend kimi-code` |
| A local model in Ollama | `docsistent docs/ --backend ollama --model gemma4:e4b` |
| A local model in llama.cpp | see [Local models with llama.cpp](#local-models-with-llamacpp) |
| An API key, or another tool | see [Choosing a model](#choosing-a-model) |

The coding tools use the login you already have, so there is no key to set up.

> **Before a full check:** the text of your documents is sent to the AI you choose.
> It also costs money or uses up your plan, unless the model runs on your computer.
> The [benchmark](#how-well-it-works) gives an idea of the price.

## Reading the report

| Verdict | Meaning |
|---|---|
| ❌ `CONTRADICTION` | The statements cannot all be true, or cannot all be followed. |
| 🧩 `GAP` | The text splits cases but forgets one, or covers it twice. |
| ❓ `AMBIGUOUS` | A sensible reading works, but a reader could be misled. |
| 🔗 `BROKEN LINK` | The link goes nowhere. |

The severity, 🔴 `high`, 🟠 `medium` or 🟡 `low`, says how much a reader would suffer from it.
`>` marks the lines that the finding is about, and `^^^^` the words that conflict, unless it is the whole text of those lines.
The other lines are the nearest ones with text.
The `#` number at the end of the first line names the finding, for [accepting](#accepting-findings) it.
The last line, `Basis`, says whether the solver supports the finding (✅) or you should look closer (👀).
Without that support a finding can still be right, so read the quotes and decide.

## Everyday commands

Add the `--backend` you chose above to each full check; without it, docsistent uses Claude.

```sh
docsistent README.md https://example.com/docs/api   # files and web pages together
docsistent https://example.com/docs/ --crawl 30     # follow links in that folder
docsistent docs/ --exclude "changelog*"             # leave files or folders out
docsistent docs/ --format md -o report.md           # also: json, sarif
docsistent docs/ --mode links --check-urls          # also request the web addresses
```

### Checking many documents together

Docsistent compares the documents **with each other**, not only each one with itself.
Give it all the folders, files and pages that should agree:

```sh
docsistent handbook/ specs/ manuals/*.pdf https://example.com/docs/ --crawl 200 --dry-run
```

`--dry-run` is free. It shows how many large calls the check needs and roughly what they cost.
More than 10 are refused until you accept them with `--max-batches N`.
If a limit is reached or a key is refused after the reading, you still get a report. It lists the suspicions that were not judged yet, and the same command judges them later.

| Size of the set | How it is compared |
|---|---|
| Fits in one call (up to about 1.5 million characters with the newest models) | Everything is read together. |
| A few times larger | In overlapping parts, so that every pair of passages meets. |
| Larger still, up to thousands of documents | Every document is read once, together with the most similar excerpts from all the others. A search on your computer picks them, without AI. |

The last way sends about 3 times the text, however large the set is.
It can miss a contradiction between statements that share few words; `--compare all` compares everything, at a much higher price.

Answers are cached, so an interrupted run resumes where it stopped and an unchanged set costs nothing to check again.
They quote your documents and are not encrypted, so treat them like the documents themselves.
They are kept until you delete them, in your user folder: `%LOCALAPPDATA%\docsistent` on Windows, `~/Library/Caches/docsistent` on macOS, `~/.cache/docsistent` on Linux, or where `--cache-dir` says.
Changing a file repeats the reading step for the parts it is in or is compared with, and possibly for the parts after it.

## What it can read

| Kind | Formats | Places are given as |
|---|---|---|
| Text | Markdown, reStructuredText, AsciiDoc, LaTeX, plain text, HTML, web pages | lines |
| PDF | `.pdf` | pages |
| Documents | Word (`.docx`), LibreOffice Writer (`.odt`) | sections |
| Presentations | PowerPoint (`.pptx`), LibreOffice Impress (`.odp`) | slides |
| Spreadsheets | Excel (`.xlsx`, `.xlsm`), LibreOffice Calc (`.ods`) | sheets and rows |
| Tables as text | `.csv`, `.tsv` | lines |
| Mails | `.eml`, Outlook (`.msg`) | the quoted text |

Diagrams written as text (Mermaid, PlantUML, ASCII) are read, and with Claude also [pictures](#comparing-pictures-with-the-text).
Other file types are refused.

<details>
<summary><b>What is left out, and how folders and web pages are read</b></summary>

- Running headers and footers are left out, and so are comments in LaTeX, Word, LibreOffice, PowerPoint and Excel files.
- Tracked changes are read as if accepted. Speaker notes and hidden slides are read.
- In spreadsheets, hidden sheets, rows and columns are read, and so are texts in shapes. Numbers are read as they are shown, such as 15% or 1,234.50 EUR.
  Of a formula the saved result is read, or the formula itself if there is none. Charts, macros and the lists for drop-down cells are not read.
- A LaTeX file is read together with the files it includes.
- A PDF next to a file with the same name in another format is taken for its export, and left out unless you name it.
- In a folder, CSV and TSV files over 200,000 bytes are taken for data and left out unless you name them.
  What separates the cells is found out from the file: commas, semicolons, tabs or `|`.
- Attachments of mails are read as documents of their own, named like `mail.eml/contract.pdf`, and so are mails in mails. Equal files are read once.
  Those that cannot be read, such as `.zip` or `.doc` files, are listed as warnings. From calendar entries and contacts in `.msg` files, only the title and the text are read.
- In a folder, files of other kinds are not read. The log names them, or counts them by kind if there are more than 10.
- In a folder, hidden files and files that Git ignores are left out; `--no-gitignore` reads the ignored ones.
- `--exclude` can be repeated and ignores case.
  Without a slash (`old`, `*.txt`) it matches a file or folder name at any depth, with one (`old/*`) the path from the checked folder or from the current one.
  It also applies to crawled pages, but not to files named on the command line.
- `--crawl` stays on the starting host and in the starting page's folder.
  `https://example.com/docs` counts as the folder `/docs/`.
  Pages that cannot be read are listed as warnings.
- A page on the internet cannot redirect to a server in your own network, whose text would then go to the AI provider.
  To check such a server, give its own address. It cannot redirect to other servers in your network either.

</details>

## Going further

### All the options

You only need to choose the model. The defaults are the settings that gave the best results in our tests without costing much more:
how much is read at once, whether a second model reads along, whether pictures are read, and how small models are asked all follow from the model.

| Option | Effect |
|---|---|
| `--passes 2` | Reads several times in different orders. In our tests this found hardly more, and brought more false suspicions. |
| `--mode deep` | Also translates every claim and lets the solver search. Slow and costly, little extra. |
| `--fail-on gap` | Least serious verdict that makes the exit code 1: `contradiction` (default), `gap` (includes broken links; default with `--mode links`), `ambiguous`, `never`. |
| `--batch-chars N` | Characters read at once, 600,000 by default. The newest models of most providers get more, 1.5 for every token they accept: about 1,500,000 for a limit of 1 million tokens. This does not apply to coding agents other than Claude Code. Antigravity gets 150,000, because it cuts longer messages. Ollama gets 40,000, which an ordinary computer can manage, and llama.cpp what the context of the server allows. Raise it if your model can read more, lower it if it has a small context. |
| `--compare related` | How [large sets](#checking-many-documents-together) are compared: `all`, `related` or `auto` (default), which takes the one that sends less text. |
| `--second-reader MODEL` | Another model of the same provider that also reads everything, because two models miss different things. `none` switches it off. Only the default Claude model has one by default. |
| `--small-model` | Asks many short questions instead of a few long ones, for models that cannot manage long texts. On by default only for models in Ollama and llama.cpp with fewer than 15 billion parameters. Larger models find more without it. |
| `--check-urls` | Also requests the web addresses that local files link to. Only the answers 404 and 410 count as broken; other failures are mentioned on the terminal. |
| `--accept-cost` | Allows a large check with an API key: over 1,000,000 characters to read, it is refused until you agree, because the owner of the key pays for it. Not accepted from `pyproject.toml`. |
| `--no-images` | Does not read the pictures, which Claude does by default, see [below](#comparing-pictures-with-the-text). |
| `--accept ID` | Accepts only this finding, see [below](#accepting-findings). |
| `--baseline FILE` | Hides the findings accepted in this file, see [below](#accepting-findings). |
| `--max-calls N` | Stops after N model calls of any size, not counting cached answers. Useful with `--mode deep`, whose number of calls is not known in advance. The same command then continues where it stopped. |
| `--max-cost USD` | Starts no more model calls once they have cost this much at API list prices. Calls that are already running still finish, so the total can end somewhat higher. Works with every backend: some tell the cost, for the others it is counted from the tokens and a built-in price list. Agents that do not tell their tokens (Kimi Code, Copilot, Hermes) are estimated. `none` switches off a limit from `pyproject.toml`. |
| `--price IN/OUT` | What the model costs, in dollars for a million tokens read and written, such as `2/10`. Needed for `--max-cost` with models that docsistent does not know, and replaces the built-in price. Not accepted from `pyproject.toml`. |
| `--cache-dir DIR` | Keeps the saved answers in another folder. Use only a folder you trust: the answers in it are believed. |
| `--smt-dir DIR` | Saves each solver-supported conflict as SMT-LIB, to replay in any solver. |
| `-v` | Shows the logic used, what its names mean, and the suspicions that were dismissed. |

Exit code 2 means the check could not run, or that part of it failed and nothing else was found.
Failed parts are listed as warnings in every format, including suspicions that could not be judged.

### Comparing pictures with the text

With Claude, docsistent also reads charts, diagrams, technical drawings, screenshots, maps and photos, and reports where they contradict the text or each other.
This is new and only works with Claude so far: docsistent does not send pictures to other providers yet. `--no-images` switches it off.
It covers PDF, Word (.docx) and PowerPoint (.pptx) files, pictures attached to mails, and pictures that Markdown, HTML and other text files link to.

```sh
docsistent manuals/ --dry-run     # no AI: how many pictures would be read
docsistent manuals/ --no-images   # only the text
```

1. The pictures are found on your computer. In a PDF this includes drawings that are not image files.
   Icons and logos are left out, and equal pictures are read once.
2. A model writes down what each picture shows, and this is checked together with the text.
3. Before a contradiction with a picture is reported, a second model looks at the picture again, without being told what is suspected.
   The report says whether it agreed, or whether you should check the picture yourself. If the picture turns out to agree with the text, nothing is reported.
   Without a second model (`--second-reader none`, or another `--model`), the first one looks again. That is weaker support, and the report says so.

Diagrams made of shapes in Word and PowerPoint need no model: which boxes an arrow connects is taken from the file.
Often only positions are stored, so an arrow counts if its ends clearly touch two shapes, or point at them from close by. Lines that branch, as in organisation charts, are followed if all of their ends are clear.
Other lines are listed as "not checked", except those that look like mere rules.

Pictures that a text file links to are read if they are in the same Git repository, or without one in the checked folder, so that a document from somebody else cannot send your private pictures to the AI provider.
Pictures on the web are only downloaded for pages that you check on the web, also with `--dry-run`, as icons can only be told apart then. At most 20 are downloaded for each one that `--max-images` allows, and 10 MB.
SVG drawings need no model either: their texts are compared, and what their lines connect.
For drawings made with draw.io, Excalidraw, Graphviz, Mermaid or PlantUML this is taken from what the program wrote into the file, if it did, and otherwise from the positions, as above.
How many lines stayed unclear is listed for each drawing.

LaTeX pictures are also looked for in the folders of `\graphicspath`, and AsciiDoc pictures in `:imagesdir:` if the document sets it, and in the `images` folder of an Antora module.

Each picture costs one small call, in our tests $0.02 to $0.03 at list price with the second look. At most 50 are read, those with a caption first; `--max-images N` changes that.
What was left out or could not be read stays listed as "not checked".

### Accepting findings

Some findings are fine as they are.
Accept them once, and see only what is new:

```sh
docsistent docs/ --baseline docsistent-baseline.json --update-baseline   # accept everything found now
docsistent docs/ --baseline docsistent-baseline.json --accept 3fa9c1     # accept only the finding #3fa9c1
docsistent docs/ --baseline docsistent-baseline.json                     # report only what is new
```

`--accept` can be repeated. The number stays the same as long as the finding quotes the same text.
If nothing changed since the report, the saved answers are used, so this costs nothing.
Commit the file, and delete an entry to see its finding again; `-v` lists what is hidden.
Findings are recognised by the quoted text, so they stay accepted when lines move and are reported again when the text changes.
As the model can find the same problem through other sentences, an accepted finding can occasionally come back.
Always check the same folders in the same way, because the documents are identified by name.

### Shared options

Options for everybody go in the `pyproject.toml` of the folder where you run the tool.
The command line overrides them, and adds to `exclude`.

```toml
[tool.docsistent]
exclude = ["changelog*", "old/*"]
baseline = "docsistent-baseline.json"
fail-on = "gap"
```

Also possible: `batch-chars`, `check-urls`, `compare`, `crawl`, `format`, `gitignore`, `images`, `max-batches`, `max-calls`, `max-cost`, `max-images`, `mode`, `model`, `passes`, `second-reader`, `small-model`, `workers`.
`accept-cost`, `backend`, `base-url`, `cache-dir`, `output`, `price` and `smt-dir` are refused, so that a repository you downloaded cannot choose who receives your documents, what you pay, which files are written or which saved answers are used.

### In GitHub Actions

This shows the findings in the pull request, through code scanning (free for public repositories).
The example uses the Claude API.
For another provider, replace the key, and add `--backend` and `--model` to `args`.
The key is a repository secret, which GitHub does not give to pull requests from forks.

<details>
<summary><b>Show the workflow file</b></summary>

```yaml
name: docs
on:
  pull_request:
    paths: ["docs/**"]
permissions:
  contents: read
  security-events: write
jobs:
  docsistent:
    if: github.event.pull_request.head.repo.full_name == github.repository
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1  # v7.0.1
      - uses: ninja7v/docsistent@2b9ad6aee1e0c298eb4c8d5fc4ccb6c647bf2d2f
        with:
          args: docs/
        env:
          ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}
```

</details>

Both actions are named by the full number of a commit, because they run where your key is: a branch or a tag can be changed later.
To update, look at what changed and put in the number of a newer [commit](https://github.com/ninja7v/docsistent/commits/main).

`args` takes what you would write on the command line, without quotes around it.
The saved answers, which quote your documents, are kept in the cache of the repository between runs, so unchanged documents cost nothing.
It runs on Linux and macOS.
The step fails if there are findings; `--fail-on never` only shows them.
In a private repository without code scanning, add `upload: "false"` below `args`; the step then only passes or fails.
For links only, `--mode links` needs no key.

## Choosing a model

**Your document text is sent to the backend you choose with `--backend`.**
Each of them has its own way to log in or its own key, listed here.
Without the option (`auto`), docsistent uses Claude and never picks another provider by itself.

**Coding tools**, with the login you already have:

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

**APIs**, with a key:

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

**Your own server**, local or not:

| Backend | Uses | Needs |
|---|---|---|
| `ollama` | local models | a running Ollama and `--model` |
| `openai-compatible` | [llama.cpp](#local-models-with-llamacpp), and any other server with the OpenAI chat format | `--base-url`, `--model`, and `DOCSISTENT_API_KEY` if it wants a key |

```sh
docsistent docs/ --backend deepseek --model deepseek-v4-pro   # with DEEPSEEK_API_KEY set
```

Good to know:

- **Accuracy depends a lot on the model, and has mostly been measured with Claude.**
  A small model can miss half of what Claude finds.
  Run the [benchmark](#how-well-it-works) with yours before you rely on it; results are welcome as an [issue](https://github.com/ninja7v/docsistent/issues).
- Run the tool only in folders you trust as much as their documents: a repository can bring its own `pyproject.toml` options and baseline, and so hide findings.

### Local models with llama.cpp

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

- Only E2B was measured (see [what the solver adds](#on-mistakes-that-were-not-made-for-it)), with Ollama. The rest follows the usual rule that a larger model in 4 bits is better than a smaller one in 8 bits.
- E2B wrote 48 tokens per second in `Q4_0` and 31 in `Q8_0` on a card with 4 GB. Whether `Q8_0` finds more was not measured.
- Give the server a context (`-c`) of at least 16384 tokens, and more for models that read long texts: 131072 is enough for 180,000 characters at once.
  A text that is too long is refused with an error, not cut.

<details>
<summary><b>More about single tools and local models</b></summary>

- `--model claude-sonnet-5-6` reads with one cheaper model instead of two.
  On [articles with known contradictions](#on-mistakes-that-were-not-made-for-it) it found 20 of 25 for $1.55, where the default found 23 and 24 for about $3.50.
- Claude Opus 5.6, the default with Claude, needs 30-day data retention; choose another with `--model`.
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
- With Ollama, docsistent asks for as much context as each text needs, whatever your Ollama settings say.
  More context takes more memory; lower `--batch-chars` if the model does not load.
- Very small local models miss most mistakes, so an empty report from them means little.
  On a PC with a 4 GB graphics card and 16 GB of memory, Gemma 4 E2B found 2 of the 9 errors in the httpx [benchmark](#how-well-it-works) in 16 minutes.
  Gemma 4 E4B did better on three short pages, but was slower, and the benchmark had to be stopped because memory ran low.
- Other local servers may cut long texts without saying so.
  Docsistent stops when the server reports far fewer tokens than were sent, but cannot notice a small cut.

</details>

## How it works

1. **Load.**
   Every format is turned into numbered lines, and links between local files are checked.
2. **Read.**
   Wide gaps, dot leaders and rulers are shortened to save tokens.
   The model reads the documents together, large sets in batches, and lists suspected conflicts with quotes.
   With Claude, a second model does the same, because each of them misses different things.
   A quote that is not in the document is looked up in the others, then replaced by the real line, or the suspicion is dropped.
3. **Merge.**
   Suspicions about the same places are joined.
4. **Judge.**
   A second call sees each suspicion with its surroundings and looks for a reading in which everything is true: other version, other platform, default versus override, an example value.
5. **Prove.**
   The quoted statements are translated to logic by a call that is not told what is suspected.
   Z3 then checks whether they can all hold, including inside each situation they describe.
   If two rules clash only when both their conditions apply, the report calls that weak support.
   A finding without support is still reported.
6. **Report.**
   The model points out findings that describe the same mistake, and only one of them is kept.
   The rest are sorted by verdict and severity.

Sets over the size of `--batch-chars` are read in [several parts](#checking-many-documents-together).
A run that needs more than 10 large calls, counting both readers, is refused unless you raise `--max-batches`.

<details>
<summary><b>Why not Lean, or a solver alone?</b></summary>

Contradictory statements compile fine in Lean; you have to find the contradiction before you can prove it.
A solver finds it directly.
But searching with the solver turned out worse than reading: it needs related statements to be put in the same group first, and conflicts spread over several pages were missed there.
So reading finds, and the solver confirms.

</details>

## How well it works

### On mistakes that were not made for it

`bench/labelled.py` uses contradictions found by others, so that the author of the tool does not mark his own work.
With the default models, one run in December 2026, and for three of the rows a second one in January 2027:

| Documents | Result | List price |
|---|---|---|
| Documentation of 17 projects, just **before** the maintainers corrected a contradiction in it | 17 of 17 found, 16 with support from the solver | $5.06 |
| The same **after** the correction, for the 14 where the statement was not just deleted | 0, then 0 of 14 still reported (only suspicions about the corrected places were judged) | $1.95, then $2.01 |
| 25 Wikipedia articles with a contradiction that people verified ([ContraDoc](https://github.com/ddhruvkr/CONTRADOC)) | 24, then 23 of 25 found | $3.45, then $3.48, both rows together |
| 25 Wikipedia articles without a known one | 7, then 8 got a finding. All but one are real inconsistencies in the text; that one is arguable | |

One cheaper model instead of two (`--model claude-sonnet-5-6`) found 20 of the 25 in the articles, for $1.55. 6 of the articles without a known one got a finding, all of them real.
One run in January 2027.

**What the solver adds**, with two small models, on 63 other articles, 23 of them with a contradiction (January 2027, one run):

| | Haiku 5.5: found | Haiku 5.5: articles without one that got a finding | Gemma 4 E2B: found | Gemma 4 E2B: articles without one that got a finding |
|---|---|---|---|---|
| The model alone, asked to find contradictions | 17 of 23 | 25 of 40 | 11 of 23 | 32 of 40 |
| docsistent | 18 of 23 | 25 of 40 | 12 of 23 | 10 of 40 |
| only the findings that the solver supports | 14 of 23 | 6 of 40 | 4 of 23 | 0 of 40 |

The solver does not find more, but it shows which findings to trust: most of the false ones have no support.
Gemma, which runs on an ordinary PC, was used with `--small-model`; without it, docsistent found 6 of 23.
More is in [the protocol](https://github.com/ninja7v/docsistent/blob/main/docs/benchmarks.md#what-each-part-adds).

Read these numbers with care too:

- The sets are small, and the first row was not repeated (`--run 2` does that, see [the protocol](https://github.com/ninja7v/docsistent/blob/main/docs/benchmarks.md)): 17 of 17 is compatible with missing one in six.
- Maintainers correct what somebody noticed, so harder contradictions are missing from the first set.
  Most of its projects are young, and some corrections may have been found with an AI.
- One label was corrected after the first run: the finding was right, but quoted another line than the label.
- Whether the findings in the last row and the other 30 in the first set are real was only checked by reading them, with an AI, not by independent people.
- The models may have seen these texts in training.

**On current documentation**, where nobody had said what is wrong: PgBouncer, RQ, NATS (protocol reference), Requests, Dramatiq and Alertmanager, one run on January 1, 2027, 678k characters, $5.49.
Of 31 contradictions reported, 23 are real and 8 true but trivial, such as sample output that does not add up. Two of the real ones had already been reported to the projects by other people.
An AI checked them, mostly against the source code of the projects; the maintainers have not been asked yet.

### On pictures

`bench/pictures.py` makes ten small PDF, Word and PowerPoint documents, each with a chart, a diagram, a technical drawing, a screenshot or a map.
In one version a sentence contradicts the picture, in the other it agrees. One run in December 2026, for $1.01 at list price:

| Documents | Result |
|---|---|
| 10 with a contradiction | 10 found, 9 of them confirmed by the second look |
| 10 without | no false alarm |

The cheaper Claude Haiku 5.5 found 9 of the 10, also without a false alarm, for about $0.04 (one run in January 2027).
These pictures are clean and simple, and were made for this test.

`bench/pictures_real.py` uses real pictures with claims by other people: 40 in each row, chosen at random, half of them with a wrong claim.
One run each in December 2026, scored with the labels of the datasets as they are:

| Pictures | Wrong claims found | of them confirmed | False alarms | of them confirmed |
|---|---|---|---|---|
| App screenshots (ScreenQA) | 20 of 20 | 19 | 1 of 20 | 1 |
| School-book diagrams (AI2D) | 17 of 20 | 17 | 1 of 20 | 1 |
| Charts in scientific papers (SciVer) | 17 of 20 | 15 | 8 of 20 | 3 |
| 40 other charts (SciVer) | 20 of 20 | 15 | 9 of 20 | 7 |

The second look was made stricter after the first three rows had been examined. Only the last row was new to the program.

The author of this test looked at the pictures behind every error, so this part is not independent:

- Screenshots and diagrams: none is a clear error of docsistent. The labels are wrong, the picture cannot settle the claim,
  or the diagram really has a mistake in it.
- Charts: in 11 of the 17 false alarms the chart does contradict the claim, although the dataset calls it right. Two are arguable.
  Four are errors of docsistent, and two of these were confirmed by the second look.
  The three misses are real: small differences, counting many peaks, and distances between clouds of points.

So check findings about dense charts yourself, also confirmed ones.

SVG drawings are read without a model. 15 of them from public documentation were each put in a page with one sentence, written by the author of the test after looking at the drawing.
One run in January 2027, for $0.57:

| Version | Wrong sentences found | False alarms |
|---|---|---|
| Comparing what the lines connect | 8 of 8 | 0 of 7 |
| Comparing only the texts, as before | 6 of 8 | 0 of 7 |

These are drawings whose lines could be read. Where they stay unclear, only the texts help.
Some pages were about the same subject, so a wrong sentence could also be noticed through another page.

### On planted mistakes

`bench/bench.py` plants errors and decoys (statements that only look contradictory) in real documentation.
These are full checks with Claude Opus 5.6, **made before a second model read along**; they have not been repeated since.

| Set | Size | Planted errors found | Confirmed by solver | False alarms on decoys | Time, list price |
|---|---|---|---|---|---|
| httpx | 72k chars | 9 of 9 | 9 | 0 of 5 | 62 s, $1.10 |
| Redis | 151k chars | 10 of 10 | 9 | 0 of 5 | 88 s, $1.58 |
| Redis inside Celery and redis.conf | 644k chars | 9, then 10 of 10 | 7, then 8 | 0 of 5 | 144 s, $6.33 |

**Cheaper:** with `--model claude-haiku-5-5`, docsistent found 7, 8 and 9 of the 9 httpx errors in three runs, and 8 of the 10 in Redis, for $0.02 to $0.03 each and without false alarms on decoys.
The solver supported 3 or 4 of them in each run.

Read these numbers with care: one to three runs each, a small set, and errors written by the author of the tool.

The reading step alone was measured again with today's version.
Judging and proving come on top of these prices.

| Set | Reader | Errors suspected | Time, list price |
|---|---|---|---|
| huge: all of the above and more pages, 1.0M chars, 34 errors | Opus 5.6 | 34 | not recorded |
| | Sonnet 5.6 | 34 | 219 s, $1.07 |
| Four PDF manuals, 975k chars, 25 known mistakes | Opus 5.6 | 17, then 16 | 113 s, $1.62 |
| | Sonnet 5.6 | 19, then 20 | 123 s, $0.88 |
| | **both, the default** | 22, then 22 | $2.50 |
| | Sonnet 5.6, `--batch-chars 600000` | 21 | 92 s, $2.63 |

The mistakes in the manuals were not planted, so nobody knows how many there are.
The 25 are those that any run has found so far: 21 by an earlier full check with Opus in smaller batches, and 4 that turned up while measuring these readers.
Compare the rows with each other, and do not take 22 of 25 for a share of all mistakes.

For sets that are too large for that, `bench/recall.py` measures whether the search for excerpts puts both sides of a known contradiction in the same call.
It makes no AI calls, so it does not show whether the model then notices them:

| Documents | Read per call | Contradictions brought together |
|---|---|---|
| huge, 1.0M chars | 200,000 | 90% |
| | 50,000 | 78% |
| huge among 2,475 pages about other software, 24M chars | 300,000 | 87% |

In a trial with six slightly different versions of every page, 71% came together: many versions of the same text make the search less sure.
Exclude old versions that do not have to agree.

<details>
<summary><b>More about these numbers</b></summary>

"Confirmed by solver" includes weakly supported overlaps, which `bench.py` now counts in a separate column.
The httpx row was measured with version 1.0.0, where 1 of the 9 confirmations was weak.
The other two rows are older: they were measured before the last fixes to loading, merging and proving.

The solver search used by `--mode deep` found 7 of the 10 Redis errors by itself, all of which reading found too.

On the large set, the first run dropped one error after reading had found it; a rerun with the same reading answers, and stricter merging and proof rules, kept it.

The design was changed after seeing the first Redis result, so Redis is not a fully independent test.

</details>

It also found mistakes in the original texts, for example:

- Celery `calling.rst`: the sample prints `hello world: 10` for 1 + 1.
- Celery `workers.rst`: `%n` is described as "Hostname only", but its example expands to the part before the `@`.
- Redis `sentinel.md`: the text configures a master called `objects-cache`, the command `objects-cache-master`.
- httpx `transports.md`: one example implements `handle_request` with a different signature from all others.

## Limits

- An empty report is not a proof.
  Conflicts can be missed.
- "Supported by the solver" is supporting evidence, not proof: it means the statements conflict *as translated*.
  Given 12 pairs of compatible statements that were chosen to be difficult, the solver wrongly confirmed 3 (`bench/proof_check.py`), for instance by losing "before version 0.8".
  Given 14 pairs from real documentation, it confirmed none (`bench/labelled.py proof`).
  The judge is what filters these.
- It checks documents against each other, not against the code.
  Consistent documentation can still be false.
- Pictures are only read with Claude, see [above](#comparing-pictures-with-the-text). With other models, or `--no-images`:
  their captions and descriptions are read, and so are text labels in SVG diagrams inside HTML pages.
  Every report except `--mode links` lists the pictures that were skipped, leaving out badges and images marked as decoration.
- Results can vary between uncached runs.

<details>
<summary><b>Smaller limits</b></summary>

- When pictures are read, these are listed as "not checked", because they cannot be read: EMF and WMF images, SmartArt, of which at most the texts are read, and old Word diagrams with lines (.docx files in the format of Word 2007).
  These are not found at all: in PowerPoint what comes from the layout, such as images and the places of titles, in AsciiDoc pictures whose folder is set outside the document (`imagesdir` in a site configuration), and in PDF files drawings that are very small or look like a table.
- A line in an SVG drawing without the data of its program is only followed if its ends are clear. In 100 drawings from public documentation, that left about 4 in 10 lines unclear.
- A document that needs more than 8 GB of memory to open is refused, except on macOS, where there is no such limit.
- An accepted finding between two pictures hides later findings between the same two, as a model words what it sees differently each time.
- When they are not, drawings in a PDF that are not image files are not listed as skipped.
- A scanned PDF must go through text recognition (OCR) first.
  Scanned pages among normal ones are listed with the pictures.
  Formulas and complex tables, such as those with titles between the rows or whole paragraphs in the cells, can come out garbled, so check such findings in the PDF.
- In a JSON report, `line` is a page, a slide or the number of a section for the documents listed in `units`. In spreadsheets it is a row, next to the name of the `sheet`; 0 stands for that name itself.
- Line numbers for web pages and HTML files refer to the HTML source.
- Links are checked only in local Markdown, reStructuredText, AsciiDoc and LaTeX files.
  Headings are checked only in Markdown, and Sphinx `:ref:` labels and `toctree` entries not at all.
  In LaTeX, references without a label are found if the main file is checked too, but not citations.
  Links to routes without a file extension are skipped, and so are web addresses unless you add `--check-urls`.
- The cost shown by `--dry-run` is a rough line based on a few runs, for the default Claude models.
- In a folder, links to files outside that folder are not followed; they are listed as warnings.

</details>

## Development

```sh
git clone https://github.com/ninja7v/docsistent && cd docsistent
uv run pytest                                  # offline, no AI calls
uv run ruff format                             # format the code
uv run ruff check --fix                        # find mistakes, fix the simple ones
sh bench/fetch.sh                              # download the benchmark documents
uv run python bench/models.py                  # are the limits and prices of the models still right? Free, no key
uv run python bench/recall.py huge 200000      # does the search find related excerpts? Free, needs saved answers
uv run python bench/labelled.py fetch          # then before, after, articles or proof instead of fetch; these cost money
uv run python bench/pictures.py                # shows how to make and check documents with pictures
uv run python bench/pictures_real.py           # the same with real pictures
uv run python bench/bench.py redis             # or httpx, big, huge; see the table for the cost, add --backend for another model
```

CI always runs `ruff format --check`, `ruff check` and the tests about the README.
The other tests run only when code, dependencies or the workflow changed: on Linux with every supported Python, on Windows and macOS with the newest.
Settings are in `pyproject.toml`.

## License

[MIT](https://github.com/ninja7v/docsistent/blob/main/LICENSE)

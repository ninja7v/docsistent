# Options

You only need to choose the model. The defaults gave the best results in our tests without costing much more.
How much is read at once, whether a second model reads along, whether pictures are read, and how small models are asked all follow from the model.

`docsistent --help` lists every option. These need more explanation:

## What is checked

| Option | Effect |
|---|---|
| `--mode links` | Checks only the links, without AI. |
| `--mode deep` | Also translates every claim and lets the solver search. Slow and costly, little extra. |
| `--check-urls` | Also requests the web addresses that local files link to. Only the answers 404 and 410 count as broken; other failures are mentioned on the terminal. |
| `--no-images` | Does not read the [pictures](pictures.md), which Claude does by default. |

## How it is read

| Option | Effect |
|---|---|
| `--batch-chars N` | [Characters read at once](#how-much-is-read-at-once). |
| `--compare related` | How [large sets](how-it-works.md#large-sets) are compared: `all`, `related` or `auto` (default), which takes the one that sends less text. |
| `--passes 2` | Reads several times in different orders. In our tests this found hardly more, and brought more false suspicions. |
| `--second-reader MODEL` | Another model of the same provider that also reads everything, because two models miss different things. `none` switches it off. Only the default Claude model has one by default. |
| `--small-model` | Asks many short questions instead of a few long ones, for models that cannot manage long texts. On by default only for models in Ollama and llama.cpp with fewer than 15 billion parameters. Larger models find more without it. |

## What it may cost

| Option | Effect |
|---|---|
| `--max-cost USD` | Starts no more model calls once they have [cost this much](#how-the-cost-is-counted) at API list prices. `none` switches off a limit from `pyproject.toml`. |
| `--price IN/OUT` | What the model costs, in dollars for a million tokens read and written, such as `2/10`. Needed for `--max-cost` with models that docsistent does not know, and replaces the built-in price. |
| `--max-calls N` | Stops after N model calls of any size, not counting cached answers. Useful with `--mode deep`, whose number of calls is not known in advance. The same command then continues where it stopped. |
| `--max-batches N` | Accepts more than 10 large calls, counting both readers. |
| `--accept-cost` | Allows a large check with an API key: over 1,000,000 characters to read, it is refused until you agree, because the owner of the key pays for it. |

## What is reported

| Option | Effect |
|---|---|
| `--fail-on gap` | Least serious verdict that makes the exit code 1: `contradiction` (default), `gap` (includes broken links; default with `--mode links`), `ambiguous`, `never`. |
| `--baseline FILE` | Hides the findings [accepted](#accepting-findings) in this file. |
| `--accept ID` | Accepts only this finding. |
| `--smt-dir DIR` | Saves each solver-supported conflict as SMT-LIB, to replay in any solver. |
| `--cache-dir DIR` | Keeps the [saved answers](#saved-answers) in another folder. Use only a folder you trust: the answers in it are believed. |
| `-v` | Shows the logic used, what its names mean, and the suspicions that were dismissed. |

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Nothing was found that `--fail-on` counts. |
| 1 | Something was found that `--fail-on` counts. |
| 2 | The check could not run, part of it failed and nothing that counts was found, or the finding for `--accept` does not exist. |

With `--fail-on never`, failed parts do not change the code.
They are listed as warnings in every format, including suspicions that could not be judged.

In a JSON report, `line` is a page, a slide or the number of a section for the documents listed in `units`.
In spreadsheets it is a row, next to the name of the `sheet`; 0 stands for that name itself.

## Accepting findings

Some findings are fine as they are. Accept them once, and see only what is new:

```sh
docsistent docs/ --baseline docsistent-baseline.json --update-baseline   # accept everything found now
docsistent docs/ --baseline docsistent-baseline.json --accept 3fa9c1     # accept only the finding #3fa9c1
docsistent docs/ --baseline docsistent-baseline.json                     # report only what is new
```

- The number of a finding, such as `#3fa9c1`, is at the end of its first line in the report. It stays the same as long as the finding quotes the same text.
- `--accept` can be repeated.
- If nothing changed since the report, the saved answers are used, so this costs nothing.
- Commit the file, and delete an entry to see its finding again; `-v` lists what is hidden.
- Findings are recognised by the quoted text. They stay accepted when lines move, and are reported again when the text changes.
- The model can find the same problem through other sentences, so an accepted finding can occasionally come back.
- An accepted finding between two pictures hides later findings between the same two, as a model words what it sees differently each time.
- Always check the same folders in the same way, because the documents are identified by name.

## Shared options

Options for everybody go in the `pyproject.toml` of the folder where you run the tool.
The command line overrides them, and adds to `exclude`.

```toml
[tool.docsistent]
exclude = ["changelog*", "old/*"]
baseline = "docsistent-baseline.json"
fail-on = "gap"
```

**Also possible:** `batch-chars`, `check-urls`, `compare`, `crawl`, `format`, `gitignore`, `images`, `max-batches`, `max-calls`, `max-cost`, `max-images`, `mode`, `model`, `passes`, `second-reader`, `small-model`, `workers`.

**Refused:** `accept-cost`, `backend`, `base-url`, `cache-dir`, `output`, `price` and `smt-dir`.
So a repository you downloaded cannot choose who receives your documents, what you pay, which files are written or which saved answers are used.

Still, run the tool only in folders you trust as much as their documents: a repository can bring its own options and baseline, and so hide findings.

## How much is read at once

| Model | Default of `--batch-chars` |
|---|---|
| Most | 600,000 characters |
| The newest models of most providers | 1.5 for every token they accept: about 1,500,000 for a limit of 1 million tokens. Not with coding agents other than Claude Code. |
| Antigravity | 150,000, because it cuts longer messages |
| Ollama | 40,000, which an ordinary computer can manage |
| llama.cpp | what the context of the server allows |

Raise it if your model can read more, lower it if it has a small context.

## How the cost is counted

- `--max-cost` works with every backend. Some tell the cost; for the others it is counted from the tokens and a built-in price list.
- Agents that do not tell their tokens (Kimi Code, Copilot, Hermes) are estimated.
- Calls that are already running still finish, so the total can end somewhat higher than the limit.
- The cost shown by `--dry-run` is a rough line based on a few runs, for the default Claude models.

If a limit is reached or a key is refused after the reading, you still get a report.
It lists the suspicions that were not judged yet, and the same command judges them later.

## Saved answers

Answers are saved, so an interrupted run resumes where it stopped and an unchanged set costs nothing to check again.

- **They quote your documents and are not encrypted**, so treat them like the documents themselves.
- They are kept until you delete them, in your user folder, or where `--cache-dir` says:

  | System | Folder |
  |---|---|
  | Windows | `%LOCALAPPDATA%\docsistent` |
  | macOS | `~/Library/Caches/docsistent` |
  | Linux | `~/.cache/docsistent` |

- Changing a file repeats the reading step for the parts it is in or is compared with, and possibly for the parts after it.
- `--no-cache` saves nothing.

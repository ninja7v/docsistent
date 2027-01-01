# Measuring how well it works

The results are in the [README](../README.md#how-well-it-works). This is how to get new ones that can be trusted.

## Rules

1. **Labels come first, and from somebody else.** A contradiction counts if the maintainers of a project corrected it, or
   if people who do not work on docsistent marked it. Write the label down before the first run.
   If a label turns out wrong, correct it and say so beside the result.
2. **No tuning on the test.** A change of a prompt made after seeing a result makes that set a development set.
   It needs new documents before it can show progress.
3. **Count both sides.** A share of found mistakes means nothing without the false alarms on documents that are right.
4. **Repeat.** Answers vary. `--run 2` and `--run 3` ask again and keep their answers apart; report the lowest and the
   highest result, not the best one.
5. **Say what was measured**: date, version, models, options, size and list price. A failed call means no score.
6. **Small numbers stay small.** Give counts, such as 17 of 17, not only percentages.

`--saved` replays the saved answers of a run for free, for instance after a change in how places are compared.
It stops instead of asking a model.

## False alarms

Read every finding that is not about a label, and give it one of these reasons.
Only the first is a success; the last is not counted as a false alarm, but listed.

| Reason | Meaning |
|---|---|
| real | The text is inconsistent, although nobody had marked it. |
| other case | The statements are about different versions, platforms, products or moments. |
| example | One side is a sample value, a placeholder or a default that the other overrides. |
| misread | The quote does not say what the finding claims, or a picture or table was read wrongly. |
| trivial | True, but no reader would be misled. |
| unclear | Two people disagree, or it takes knowledge that is not in the documents. |

The best judges are people who know the subject and do not know which model or version made the finding.

## Another model or provider

Accuracy has been measured with Claude, and in one run with Codex (`gpt-6-luna`), which found 12 of the 25 contradictions in `articles`. A result for another model should have these lines, each with its run:

| | |
|---|---|
| Found before the correction | of 17, with the number supported by the solver |
| Articles with a contradiction found | of 25 |
| Articles without one that got a finding | of 25, with the reasons above |
| Calls that failed or had an answer of the wrong form | of all calls |
| Price or tokens, and time | |

```sh
python bench/labelled.py fetch
python bench/labelled.py articles --backend openai --model MODEL --accept-cost --max-calls 300
```

This costs money. Start with `articles`, which is the smaller one, and a limit.

## Tables in PDF files

`python bench/tables.py` is free: no model is asked. It prints 38 tables of the kinds that manuals have, with Edge or
Chrome and with LaTeX, converts them as docsistent does, and looks up every value by its name and column title.

| January 2027, 1,228 values | In the right place | Beside its name, but without a clear title | In a wrong place | Lost from its name |
|---|---|---|---|---|
| The library alone (liteparse 2.26) | 759 | 64 | 52 | 343 |
| With `formats/worker/tables.py` | 1210 | 18 | 0 | 0 |

The first row has 10 values fewer, because empty cells are not counted where a table was lost.
These tables were also used to write the correction, so the second row does not say how it does on others. 12 real
documents, such as data sheets and standards, were only compared by eye: 51 of 558 pages changed, most for the better.
A page keeps what the library made of it if the corrected one would lack a letter or digit.

## The table of models

`MODELS` in `src/docsistent/llm.py` says how much each model can read and whether it reads images.
Before each release, run `python bench/models.py`. It is free and shows what differs from the public list of OpenRouter.
That list is a hint: check the documentation of the provider, then change the table and the date above it.

## What each part adds

`bench/parts.py` lets one model check the same articles alone and with each part of docsistent, and counts a contradiction
only if one finding cites both of its halves. Its `dev` articles were used to choose the design of `--small-model`, with
Gemma only. These are the 63 `test` articles, 23 with a known contradiction, in January 2027:

| | Haiku 5.5: found | in 40 others | Gemma 4 E2B: found | in 40 others |
|---|---|---|---|---|
| The model alone | 17 | 47 findings in 25 articles | 11 | 106 in 32 |
| docsistent, usual way | 18 | 32 in 25 | 6 | 19 in 17 |
| only what the solver supports | 14 | 7 in 6 | not measured | not measured |
| `--small-model` | 16 | 32 in 18 | 12 | 18 in 10 |
| only what the solver supports | 16 | 7 in 5 | 4 | 0 |

- The others have no *known* contradiction. Some of what was found there looks real, such as "all films from before 1950
  are lost" and "several survived". Nobody has checked these one by one.
- Gemma was run twice on `test`. The second run, shown here, followed a review that fixed mistakes in the program; nothing
  was adjusted to these articles. The first gave 12 found and 17 findings in 9 articles, and 3 supported by the solver.

Articles are not software documentation. With the planted errors of `bench/bench.py httpx` (9 errors):

| | Usual way | `--small-model` |
|---|---|---|
| Haiku 5.5 | 7, 8 and 9 in three runs, 16 to 20 calls | 3, 345 calls |
| Gemma 4 E2B | 0 | 2, 1,188 calls |

So `--small-model` is only for models that fail at long texts.

With a model in llama.cpp, use `--backend openai-compatible --base-url http://127.0.0.1:8080/v1`. In January 2027, Gemma 4
E2B (`Q4_0`) took about 3 minutes per article that way on a GTX 1650 with 4 GB, so only 3 articles were tried, without a
failed call. These are too few to compare it with Ollama.

`bench/combined.py` has generated rules, where several are impossible together, and twins where they are not. They are
made for a solver, so they show what it can add, not how often real documents need it. Right answers:

| | Gemma 4 E2B, 2 to 6 statements | Haiku 5.5, 2 to 6 | Haiku 5.5, 12 and 24 |
|---|---|---|---|
| The model alone | 60 of 72 | 18 of 18 | 35 of 36 |
| It translates with docsistent's prompt, Z3 decides | 22 of 72 | 16 of 18 | 31 of 36 |
| It fills in simple forms, code translates, Z3 decides | 66 of 72 | 18 of 18 | not measured |

So the solver is no better than these models at noticing such contradictions: a translation can go wrong as well. What it
adds is a second, independent check of what was found. The forms (`bench/forms.py`) are not part of docsistent: with Gemma
they confirmed nothing in real articles, and searching with them only brought false suspicions.

## Why these defaults

Reading more often or thinking longer was tried with Haiku 5.5 on 43 `dev` articles of `bench/parts.py`, 23 of them with a
known contradiction. Counted are the suspicions after reading, before the judge, in January 2027:

| | Contradictions suspected | Suspicions in the 20 others |
|---|---|---|
| One pass, the default | 21 of 23 | 22 |
| `--passes 2` | 22 | 27 |
| `--passes 3` | 22 | 29 |
| One pass with more thinking | 22 | 22 |

With the planted errors, two passes found 8 and 8 of 9 in httpx (one pass: 7, 8 and 9) and 8 and 9 of 10 in Redis (one
pass: 8). Differences this small can be chance, so the cheaper setting stays the default.

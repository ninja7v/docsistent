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

## The table of models

`MODELS` in `src/docsistent/llm.py` says how much each model can read and whether it reads images.
Before each release, run `python bench/models.py`. It is free and shows what differs from the public list of OpenRouter.
That list is a hint: check the documentation of the provider, then change the table and the date above it.

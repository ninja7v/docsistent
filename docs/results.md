# How well it works

In short:

- On contradictions that other people had found, docsistent with its default models found almost all.
- The solver does not find more, but it shows which findings to trust: with two small models, most false ones had no support.
- Smaller models find less, and dense charts still bring false alarms.

All sets are small, so read the numbers with care. [Measuring](benchmarks.md) explains how to get new ones.

## On mistakes that were not made for it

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
More is in [the protocol](benchmarks.md#what-each-part-adds).

Read these numbers with care too:

- The sets are small, and the first row was not repeated (`--run 2` does that, see [the protocol](benchmarks.md)): 17 of 17 is compatible with missing one in six.
- Maintainers correct what somebody noticed, so harder contradictions are missing from the first set.
  Most of its projects are young, and some corrections may have been found with an AI.
- One label was corrected after the first run: the finding was right, but quoted another line than the label.
- Whether the findings in the last row and the other 30 in the first set are real was only checked by reading them, with an AI, not by independent people.
- The models may have seen these texts in training.

**On current documentation**, where nobody had said what is wrong: PgBouncer, RQ, NATS (protocol reference), Requests, Dramatiq and Alertmanager, one run on January 1, 2027, 678k characters, $5.49.
Of 31 contradictions reported, 23 are real and 8 true but trivial, such as sample output that does not add up. Two of the real ones had already been reported to the projects by other people.
An AI checked them, mostly against the source code of the projects; the maintainers have not been asked yet.

## On pictures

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

Two smaller trials in January 2027:

- **Pictures that text files link to:** ten excerpts from the documentation of FastAPI, Prometheus, Hugo and VS Code, checked with Sonnet 5.6 for $0.29.
  A sentence that contradicts the screenshot was added to five, one that agrees to the others. All five were found, without a false alarm.
- **Lines in SVG drawings:** in 100 drawings from public documentation, 376 connections were found and 281 lines stayed unclear.
  Six of the drawings were compared with their pictures by eye, without finding a wrong connection.

## On planted mistakes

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

### More about these numbers

- "Confirmed by solver" includes weakly supported overlaps, which `bench.py` now counts in a separate column.
- The httpx row was measured with version 1.0.0, where 1 of the 9 confirmations was weak.
- The other two rows are older: they were measured before the last fixes to loading, merging and proving.
- The solver search used by `--mode deep` found 7 of the 10 Redis errors by itself, all of which reading found too.
- On the large set, the first run dropped one error after reading had found it; a rerun with the same reading answers, and stricter merging and proof rules, kept it.
- The design was changed after seeing the first Redis result, so Redis is not a fully independent test.

</details>

## Mistakes it found

The benchmarks also brought up mistakes in the original texts, for example:

- Celery `calling.rst`: the sample prints `hello world: 10` for 1 + 1.
- Celery `workers.rst`: `%n` is described as "Hostname only", but its example expands to the part before the `@`.
- Redis `sentinel.md`: the text configures a master called `objects-cache`, the command `objects-cache-master`.
- httpx `transports.md`: one example implements `handle_request` with a different signature from all others.

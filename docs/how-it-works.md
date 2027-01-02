# How it works

![Load, read, merge, judge, prove, report](workflow.svg)

The pictures at the bottom follow one example: two pages that give different ports.

An AI model finds and judges the problems. Where possible, a logic solver ([Z3](https://github.com/Z3Prover/z3)) checks them too.

1. **Load.**
   Every format is turned into numbered lines, and links between local files are checked.
2. **Read.**
   The model reads the documents together and lists suspected conflicts with quotes.
   - With Claude, a second model does the same, because each of them misses different things.
   - A quote that is not in the document is looked up in the others, then replaced by the real line, or the suspicion is dropped.
   - Wide gaps, dot leaders and rulers are shortened to save tokens.
3. **Merge.**
   Suspicions about the same places are joined.
4. **Judge.**
   A second call sees each suspicion with its surroundings and looks for a reading in which everything is true: other version, other platform, default versus override, an example value.
5. **Prove.**
   The quoted statements are translated to logic by a call that is not told what is suspected.
   - Z3 then checks whether they can all hold, including inside each situation they describe.
   - If two rules clash only when both their conditions apply, the report calls that weak support.
   - A finding without support is still reported.
6. **Report.**
   The model points out findings that describe the same mistake, and only one of them is kept.
   The rest are sorted by verdict and severity.

## What changes the steps

| With | What is different |
|---|---|
| [Pictures](pictures.md) | They are turned into statements before step 2, and looked at again after step 4. |
| `--small-model` | Step 2 asks many short questions, also about pairs of similar statements, and asks again about each suspicion. |
| `--mode deep` | After step 2, all claims are also translated and the solver searches them for conflicts. What it finds joins the other suspicions in step 3. |
| `--mode links` | Only the links are checked, without AI. |

## Large sets

Docsistent compares the documents **with each other**, not only each one with itself.

| Size of the set | How it is compared |
|---|---|
| Fits in one call (up to about 1.5 million characters with the newest models) | Everything is read together. |
| A few times larger | In overlapping parts, so that every pair of passages meets. |
| Larger still, up to thousands of documents | Every document is read once, together with the most similar excerpts from all the others. A search on your computer picks them, without AI. |

- The last way sends about 3 times the text, however large the set is.
- It can miss a contradiction between statements that share few words. `--compare all` compares everything, at a much higher price.
- "One call" is the size of [`--batch-chars`](options.md#how-much-is-read-at-once).
- A run that needs more than 10 large calls, counting both readers, is refused unless you raise `--max-batches`. `--dry-run` shows for free how many it needs, and roughly what they cost.

## Why not Lean, or a solver alone?

- Contradictory statements compile fine in Lean; you have to find the contradiction before you can prove it.
- A solver finds it directly. But searching with the solver turned out worse than reading: it needs related statements to be put in the same group first, and conflicts spread over several pages were missed there.

So reading finds, and the solver confirms.

## Limits

- **An empty report is not a proof.** Conflicts can be missed.
- **"Supported by the solver" is evidence, not proof.** It means the statements conflict *as translated*.
  - Given 12 pairs of compatible statements that were chosen to be difficult, the solver wrongly confirmed 3 (`bench/proof_check.py`), for instance by losing "before version 0.8".
  - Given 14 pairs from real documentation, it confirmed none (`bench/labelled.py proof`).
  - The judge is what filters these.
- **Documents are checked against each other, not against the code.** Consistent documentation can still be false.
- **Results can vary** between uncached runs.
- **Formulas and complex tables in PDF files** can come out garbled, such as tables with titles between the rows or whole paragraphs in the cells. Check such findings in the PDF.
- **Line numbers** for web pages and HTML files refer to the HTML source.
- **Memory:** a document that needs more than 8 GB to open is refused, except on macOS, where there is no such limit.

More limits are in [What docsistent can read](formats.md) and [Pictures](pictures.md#what-is-not-read).

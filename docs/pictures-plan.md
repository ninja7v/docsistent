# Plan: comparing pictures with the text

Goal: report where a chart, diagram, drawing, screenshot, map or photo contradicts the text, or another picture.
Describing pictures is only a means.

## Approach

| Approach | For | Against |
|---|---|---|
| **A. Read each picture into statements, put them at its place in the document, then check as usual** (chosen) | Compares a picture with *all* documents, not only the text beside it. Reuses quotes, judge, solver, report and cache. Each picture is paid for once. | A misread picture could cause a false alarm, so a second look is needed. |
| B. Ask per picture: "does this contradict the text around it?" | Simple | Misses contradictions with other pages, and the question suggests the answer |
| C. Add all pictures to the large reading call | One step | Costly, not cached per picture, and nothing to quote or verify |

## Steps

1. **Find** (no AI). Each format returns its pictures with page, slide or section, position, caption and the text around it.
   - PDF: regions with vector graphics or images are found by position, and that part of the page is rendered. So drawn charts count too.
   - DOCX and PPTX: embedded images, with their paragraph or shape. Charts made in Office are already read as tables of values.
2. **Filter** (no AI). Left out: icons, images repeated like a logo, unsupported or too large files. Equal pictures are read once.
   Photos are not left out by kind: the model says whether there is anything to compare.
3. **Read** (one small call each, cached). The model writes only what is visible, as short statements.
   The text around it gives the subject and is declared possibly wrong, so that it is not copied.
4. **Check** as usual. The judge knows that values read off a chart are approximate.
5. **Look again**, only for findings with a picture. The other model gets the picture and all statements, without being told
   what is suspected, and says for each whether the picture shows it, contradicts it, or does not tell.
   - shows what was read, and contradicts the text: **confirmed**
   - does not tell: **potential**
   - shows both: the finding is dismissed
   - contradicts what was read: the picture was misread, and the finding is dismissed
6. **Report**. The place in the picture's page, caption and status are shown.
   What was left out, unreadable or failed stays under "not checked", with the reason.

## Parts

| Part | Role | To extend |
|---|---|---|
| `Format.pictures(body)` | finds the pictures of one format | add the method to another format |
| `formats/worker/pictures.py` | does it in the isolated process | |
| `pictures.py` | filter, read, place in the document, look again | |
| `LLM.ask(..., images=)` | sends pictures | add a provider to `SEES` and send them in its call; `MODELS` tells which models can read images |

It is on by default with Claude since January 2027, for up to 50 pictures (`--no-images` switches it off). `--dry-run` shows how many pictures would be sent.

## Phases

1. Done: PDF, DOCX, PPTX with Claude, connectors in PPTX, and two benchmarks with false alarms counted: made for the test
   (`bench/pictures.py`) and with real pictures (`bench/pictures_real.py`).
2. Done: diagrams made of shapes in DOCX, without AI. Word seldom stores what a line is attached to (in none of the
   2,149 test files of LibreOffice), so what the ends of a line touch is computed. Unclear lines are listed, not guessed.
   Lines that branch, as in organisation charts, are followed if none of their ends is loose.
   The same rules (`formats/worker/diagrams.py`) apply to PowerPoint lines that are not attached to shapes.
   EMF and WMF files, SmartArt and the drawings of Word 2007 are listed as not checked, with the reason.
3. Done: pictures that Markdown, HTML and other text files link to (`linked.py`), and the texts of SVG drawings, without AI.
   Finding them was tried on the documentation of FastAPI, Prometheus, Hugo and VS Code.
   Ten excerpts of these were then checked with Sonnet 5.6: a sentence that contradicts the screenshot was added to five,
   and one that agrees to the other five. All five were found, without a false alarm, for $0.29 (January 2027).
   What the lines in an SVG connect is read from the data of draw.io, Excalidraw, Graphviz, Mermaid and PlantUML, or else
   from the positions (`formats/worker/svg.py`). Tried on 100 drawings with texts from public documentation: 376 connections
   found, 281 lines unclear. Six of the drawings were compared with their pictures by eye, without finding a wrong one.
4. Other providers.

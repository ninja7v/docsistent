# Pictures

With Claude, docsistent also reads charts, diagrams, technical drawings, screenshots, maps and photos.
It reports where they contradict the text or each other.

- **Only with Claude so far:** pictures are not sent to other providers yet.
- **On by default** for up to 50 pictures, those with a caption first. `--max-images N` changes the number, `--no-images` switches it off.
- **Cost:** one small call for each picture, in our tests $0.02 to $0.03 at list price with the second look.
- **Not checked:** what was left out or could not be read is listed in the report. A few kinds are [not found at all](#what-is-not-read).

```sh
docsistent manuals/ --dry-run     # no AI: how many pictures would be read
docsistent manuals/ --no-images   # only the text
```

[Results](results.md#on-pictures) shows how well this works. Check findings about dense charts yourself.

## Where pictures are found

| In | What |
|---|---|
| PDF | images and drawn graphics, which are found by their position |
| Word (`.docx`), PowerPoint (`.pptx`) | images in the file; charts made in Office are read as tables of values, with any model |
| Mails | attached pictures |
| Markdown, HTML and other text files | pictures they link to |

Icons and logos are left out, and equal pictures are read once.

**Pictures that a text file links to** are read only if they are in the same Git repository, or without one in the checked folder.
So a document from somebody else cannot send your private pictures to the AI provider.

**Pictures on the web** are only downloaded for pages that you check on the web:

- also with `--dry-run`, as icons can only be told apart then
- at most 20 for each one that `--max-images` allows, and 10 MB

**LaTeX** pictures are also looked for in the folders of `\graphicspath`.
**AsciiDoc** pictures are also looked for in `:imagesdir:` if the document sets it, and in the `images` folder of an Antora module.

## How a picture is compared

1. **Find.** The pictures are found on your computer, without AI.
2. **Read.** A model writes down only what each picture shows, as short statements.
   The text around the picture tells it the subject, but is declared possibly wrong, so that it is not copied.
3. **Check.** The statements take the picture's place in the document, and everything is checked together as usual.
4. **Look again.** Before a contradiction is reported, a second model looks at the picture, without being told what is suspected.

| The second look says that the picture | Result |
|---|---|
| shows what was read, and contradicts the text | reported as confirmed |
| does not tell | reported, for you to check yourself |
| agrees with the text too, or was misread | nothing is reported |

Without a second model (`--second-reader none`, or another `--model`), the first one looks again.
That is weaker support, and the report says so.

**Why are pictures turned into statements first?** The other ways are worse:

- Asking "does this picture contradict the text around it?" misses contradictions with other pages, and the question suggests the answer.
- Sending all pictures with the large reading call is costly, and leaves nothing to quote or verify.

## Diagrams that need no model

**Shapes in Word and PowerPoint.** Which boxes an arrow connects is taken from the file.

- Often only positions are stored. Then an arrow counts if its ends clearly touch two shapes, or point at them from close by.
- Lines that branch, as in organisation charts, are followed if all of their ends are clear.
- Other lines are listed as "not checked", except those that look like mere rules.

**SVG drawings.** Their texts are compared, and what their lines connect.

- For draw.io, Excalidraw, Graphviz, Mermaid and PlantUML this is taken from what the program wrote into the file, if it did.
- Otherwise it is taken from the positions, as above: a line is followed only if its ends are clear.
- In 100 drawings from public documentation, that left about 4 in 10 lines unclear. How many is listed for each drawing.

## What is not read

Listed as "not checked":

- EMF and WMF images
- SmartArt, of which at most the texts are read
- old Word diagrams with lines (`.docx` files in the format of Word 2007)

Not found at all:

- in PowerPoint, what comes from the layout, such as images and the places of titles
- AsciiDoc pictures whose folder is set outside the document (`imagesdir` in a site configuration)
- drawings in PDF files that are very small or look like a table

With `--no-images` or another provider than Claude:

- Captions and descriptions of pictures are still read, and so are text labels in SVG diagrams inside HTML pages.
- Every report except `--mode links` lists the skipped pictures, leaving out badges and images marked as decoration.
- Drawings in a PDF that are not image files are not listed.

## For developers

| Part | Role | To extend |
|---|---|---|
| `Format.pictures(body)` | finds the pictures of one format | add the method to another format |
| `formats/worker/pictures.py` | does it in the isolated process | |
| `formats/worker/diagrams.py`, `svg.py` | what lines connect, without AI | |
| `linked.py` | pictures that text files link to | |
| `pictures.py` | filters, reads, places in the document, looks again | |
| `LLM.ask(..., images=)` | sends pictures | add a provider to `SEES` and send them in its call; `models.json` tells which models can read images |

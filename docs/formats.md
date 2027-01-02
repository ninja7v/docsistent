# What docsistent can read

| Kind | Formats | Places are given as |
|---|---|---|
| Text | Markdown, reStructuredText, AsciiDoc, LaTeX, plain text, HTML, web pages | lines |
| PDF | `.pdf` | pages |
| Documents | Word (`.docx`), LibreOffice Writer (`.odt`) | sections |
| Presentations | PowerPoint (`.pptx`), LibreOffice Impress (`.odp`) | slides |
| Spreadsheets | Excel (`.xlsx`, `.xlsm`), LibreOffice Calc (`.ods`) | sheets and rows |
| Tables as text | `.csv`, `.tsv` | lines |
| Mails | `.eml`, Outlook (`.msg`) | the quoted text |

- Diagrams written as text (Mermaid, PlantUML, ASCII) are read.
- Pictures are read with Claude, see [Pictures](pictures.md).
- Other file types are refused.

## Documents

- **Left out:** running headers and footers, and comments in LaTeX, Word, LibreOffice, PowerPoint and Excel files.
- **Tracked changes** are read as if accepted.
- **Speaker notes and hidden slides** are read.
- **LaTeX** files are read together with the files they include.
- **PDF** files next to a file with the same name in another format are taken for its export, and left out unless you name them.
- **Scanned PDF** files must go through text recognition (OCR) first. Scanned pages among normal ones are listed with the pictures.

## Spreadsheets and tables

- Hidden sheets, rows and columns are read, and so are texts in shapes.
- Numbers are read as they are shown, such as 15% or 1,234.50 EUR.
- Of a formula the saved result is read, or the formula itself if there is none.
- Charts, macros and the lists for drop-down cells are not read.
- In a folder, CSV and TSV files over 200,000 bytes are taken for data and left out unless you name them.
- What separates the cells is found out from the file: commas, semicolons, tabs or `|`.

## Mails

- Attachments are read as documents of their own, named like `mail.eml/contract.pdf`, and so are mails in mails.
- Equal files are read once.
- Those that cannot be read, such as `.zip` or `.doc` files, are listed as warnings.
- From calendar entries and contacts in `.msg` files, only the title and the text are read.

## Folders

- Files of other kinds are not read. The log names them, or counts them by kind if there are more than 10.
- Hidden files and files that Git ignores are left out; `--no-gitignore` reads the ignored ones.
- Links to files outside the folder are not followed; they are listed as warnings.

`--exclude` leaves out more. It can be repeated and ignores case:

| Pattern | Matches |
|---|---|
| without a slash: `old`, `*.txt` | a file or folder name at any depth |
| with a slash: `old/*` | the path from the checked folder, or from the current one |

It also applies to crawled pages, but not to files named on the command line.

## Web pages

- `--crawl N` stays on the starting host and in the starting page's folder. `https://example.com/docs` counts as the folder `/docs/`.
- Pages that cannot be read are listed as warnings.
- A page on the internet cannot redirect to a server in your own network, whose text would then go to the AI provider.
  To check such a server, give its own address. It cannot redirect to other servers in your network either.

## Links

- Links are checked only in local Markdown, reStructuredText, AsciiDoc and LaTeX files.
- Headings are checked only in Markdown. Sphinx `:ref:` labels and `toctree` entries are not checked at all.
- In LaTeX, references without a label are found if the main file is checked too, but not citations.
- Links to routes without a file extension are skipped.
- Web addresses are skipped too, unless you add `--check-urls`.

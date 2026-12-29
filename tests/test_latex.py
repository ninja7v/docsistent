import time

import pytest

from docsistent.document import Doc, locate
from docsistent.formats import LATEX
from docsistent.links import check_links
from docsistent.load import load


def read(text):
    return LATEX.read(text.encode()).lines


def broken(folder, source="."):
    return [(b.doc, b.line, b.target) for b in check_links(load([str(folder / source)]))]


@pytest.mark.parametrize(
    "source, shown",
    [
        ("a % old: b", "a "),
        (r"50\% of % x", r"50\% of "),
        (r"new line \\% x", r"new line \\"),
        (r"\url{http://x.org/a%20b} c", r"\url{http://x.org/a%20b} c"),
        (r"\verb|%d| and \verb+%s+ % x", r"\verb|%d| and \verb+%s+ "),
        (r"\lstinline[language=C]!%d! \lstinline{%d} \mintinline{c}{%d}% x", None),
        (r"the character |%| is \emph{special}", r"the character |%| is \emph{special}"),
        ("a\n\\begin{comment}\nold\n\\end{comment}\nb", "a\n\n\n\nb"),
        ("a\n\\iffalse\nold\n\\else\nnew\n\\fi", "a\n\n\n\nnew\n\\fi"),
        (
            '\\begin{lstlisting}\nprintf("%d")\n\\end{lstlisting}% x',
            '\\begin{lstlisting}\nprintf("%d")\n\\end{lstlisting}',
        ),
        ("\\begin{minted}{c}\n%d", "\\begin{minted}{c}\n%d"),  # not closed
        ("Write \\end{document} last.\nMore.", "Write \\end{document} last.\nMore."),
    ],
)
def test_only_comments_are_left_out(source, shown):
    assert "\n".join(read(source)) == (source.removesuffix("% x") if shown is None else shown)


def test_headings():
    lines = read(
        r"""\chapter{Limits \& \texttt{max\_size}\label{ch}}
\section*[short]{A {nested {title}}
  on two lines}
% \section{no}
\begin{verbatim}
\section{no}
\end{verbatim}
\sectionmark{no}
\begin{frame}[fragile]{Slide}
\subsection
  {Late}"""
    )
    assert LATEX.headings(lines) == [
        (1, 2, "Limits & maxsize"),  # underscores are dropped as in every format
        (2, 3, "A nested title on two lines"),
        (9, 6, "Slide"),
        (10, 4, "Late"),
    ]
    assert Doc("a.tex", lines).heading_path(12)[-1] == "Late"


def test_images():
    lines = read(
        "\\includegraphics[width=\\textwidth]{plots/a}\n\\begin{verbatim}\n\\includegraphics{b}\n\\end{verbatim}"
    )
    assert Doc("a.tex", lines).images() == [(1, "plots/a")]


@pytest.mark.parametrize(
    "quote",
    [
        r"The \textbf{default} timeout is \SI{30}{s}",
        "The default timeout is 30s",
        "limit of 5% -- see ``Limits''",
        'limit of 5% \u2013 see "Limits"',
    ],
)
def test_quotes_are_found_with_and_without_markup(quote):
    doc = Doc(
        "a.tex", read("x\nThe \\textbf{default} timeout\nis~\\SI{30}{s}, with a limit\nof 5\\% -- see ``Limits''.")
    )
    assert locate(doc, quote)
    assert not locate(doc, "The default timeout is 60s")


@pytest.mark.parametrize(
    "source, quote",
    [
        (r"at most 10\,ms\ or 5~s", "at most 10 ms or 5 s"),
        (r"\item[Timeout] is 30 seconds", "Timeout is 30 seconds"),
        (r"la dur\'ee par d\'{e}faut, \`a 5", "la dur\u00e9e par d\u00e9faut, \u00e0 5"),
        (r"na\"{\i}ve fa\c{c}ade", "na\u00efve fa\u00e7ade"),
        (r"first\\'second' line", "first'second' line"),
    ],
)
def test_quotes_are_found_as_printed(source, quote):
    doc = Doc("a.tex", read(source))
    assert locate(doc, quote) and locate(doc, source)


@pytest.fixture
def book(tmp_path):
    (tmp_path / "chapters").mkdir()
    (tmp_path / "main.tex").write_text(
        "\\documentclass{book}\n\\input{glyphtounicode}\n\\newcommand{\\sect}[1]{\\section{#1}\\label{sec:#1}}\n"
        "\\begin{document}\n\\include{chapters/one}\n\\input{chapters/two.tex}\n\\end{document}\n",
        encoding="utf-8",
    )
    (tmp_path / "chapters" / "one.tex").write_text(
        "\\chapter{One}\\label{one}\n\\ref{two} \\cref{one, gone} \\hyperref[nope]{x} \\ref{sec:macro} \\pageref{LastPage}\n"
        "\\verb|\\ref{code}| \\newcommand{\\fig}[1]{\\ref{fig:#1}}\n",
        encoding="utf-8",
    )
    (tmp_path / "chapters" / "two.tex").write_text(
        "\\begin{lstlisting}[label=two]\n\\end{lstlisting}\n\\input{chapters/three}\n", encoding="utf-8"
    )
    (tmp_path / "chapters" / "three.tex").write_text(
        "\\href{no.pdf}{x} \\url{https://x.org} \\url{www.x.org/a.pdf}", encoding="utf-8"
    )
    return tmp_path


def test_references(book):
    expected = [("chapters/one.tex", 2, "gone"), ("chapters/one.tex", 2, "nope"), ("chapters/three.tex", 1, "no.pdf")]
    assert broken(book) == expected


def test_references_are_not_judged_without_the_whole_document(book):
    assert not broken(book, "chapters/one.tex")
    with (book / "main.tex").open("a", encoding="utf-8") as f:
        f.write("\\input{generated.labels}")
    assert ("chapters/one.tex", 2, "gone") not in broken(book)


def test_missing_parts(book):
    with (book / "main.tex").open("a", encoding="utf-8") as f:
        f.write(
            "\\include{gone}\n\\input{chapters/gone}\n\\input{\\jobname/x}\n\\import{chapters}{one}\n\\import{no/}{one}"
        )
    assert [x for x in broken(book) if x[0] == "main.tex"] == [
        ("main.tex", 8, "gone"),
        ("main.tex", 9, "chapters/gone"),
        ("main.tex", 12, "no/one"),
    ]


def test_a_file_is_read_with_its_parts(book, monkeypatch):
    monkeypatch.chdir(book)
    names = ["main.tex", "chapters/one.tex", "chapters/two.tex", "chapters/three.tex"]
    assert [d.name for d in load(["main.tex"])] == names
    assert [d.name for d in load(["main.tex"], exclude=["two.tex"])] == names[:2]


def test_parts_outside_the_folder_are_not_read(book):
    (book / "secret.tex").write_text("secret", encoding="utf-8")
    (book / "chapters" / "one.tex").write_text("\\input{../secret} \\input{one}", encoding="utf-8")
    warnings = []
    docs = load([str(book / "chapters" / "one.tex")], warnings=warnings)
    assert len(docs) == 1 and "secret" in warnings[0]


def test_unclosed_and_long_input_does_not_hang():
    start = time.time()
    for text in (
        "\\section" + " " * 50_000,
        "\\section{" * 5_000,
        "\\begin{verbatim}" * 5_000,
        "\\begin{comment}" * 500,
        "\\iffalse " * 500,
        "\\verb|" + "x" * 50_000,
        "\\ref[" * 5_000,
        "\\begin{frame}" + "[" * 20_000,
        "\\input " + "{" * 50_000,
        "%|" * 20_000,
    ):
        lines = read(text)
        list(LATEX.headings(lines)), list(LATEX.links(lines)), list(LATEX.images(lines)), LATEX.plain(text)
    assert time.time() - start < 5

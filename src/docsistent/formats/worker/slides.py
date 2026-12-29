"""Where the slides of a presentation start, which anydoc does not tell."""

import re

from archive import MARK


def start(number: int, hidden: bool) -> str:
    """The text to put at the start of a slide before the conversion."""
    return f"{MARK}Slide {number}{' (hidden)' if hidden else ''}"


def finished(markdown: str, count: int) -> str:
    """With a heading at the start of each slide, above its title. Raises ValueError if a slide is missing."""
    lines, found = [], []
    for line in markdown.split("\n"):
        if title := re.search(rf"{MARK}(Slide (\d+)(?: \(hidden\))?)", line):  # it can be in bold
            found.append(title[2])
            lines.append(f"# {title[1]}")
        else:
            lines.append(re.sub(r"^#(?=\s|$)", "##", line))  # only slides are at the first level
    expected = [str(n) for n in range(1, count + 1)]
    if missing := sorted(set(expected) - set(found), key=int):
        raise ValueError(f"slide {missing[0]} cannot be read")
    if not found or found != expected:
        raise ValueError("its slides cannot be told apart")
    return "\n".join(lines)

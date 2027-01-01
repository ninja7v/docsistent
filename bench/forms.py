"""Logic for small models: they say which of a few simple forms a statement has, and code writes the formula.

Small models understand "the gateway starts before the mailer", but make mistakes when they have to invent variables and
write expressions for it, and use other names for the same thing in the next statement. A statement that fits none of
the forms is left out.

This is an experiment for combined.py, and docsistent does not use it. With Gemma 4 E2B it was better than the free
translation (prompts.FORMALISE) for short rules. But in real articles (parts.py) it confirmed nothing where the free
translation confirmed 3 findings, and a search of whole articles only brought false suspicions.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from docsistent.llm import STR, arr, obj
from docsistent.logic import Rule, Theory, Var
from docsistent.prompts import UNTRUSTED
from docsistent.related import stem

FORMS = f"""You sort a statement into a simple form: its kind, the names, the property and the value.

Kinds:
- before: about time or order. One thing comes, starts, happens or has to be ready earlier than another. names: the earlier one, the later one.
- equals, not_equals: a property of one thing has exactly this value, or never has it. at_most, at_least: it has a limit, such as "never more than" or "no less than". names: the thing that has the property, or that it is meant for. property: one or two words for what is measured, always the same words for the same thing. value: the number without its unit, or a word.
- on: one thing is enabled, active or present. names: the thing.
- off: one thing is disabled, inactive or missing. names: the thing.
- requires: about being enabled, not about time. Whenever one thing is enabled, another one is enabled too. names: the one that needs the other, the one that is needed.
- total_at_most: several things together have at most this value. names: all of them. property and value as above.
- other: anything else, or not certain.

Use the shortest name for a thing. Leave property and value empty if the kind does not need them.

Examples:
"Run the lexer, then the parser." before, [lexer, parser]
"The lexer must be finished when the parser begins." before, [lexer, parser]
"The queue holds up to 50 jobs." at_most, [queue], jobs, 50
"12 seats are kept for the press." equals, [press], seats, 12
"The siren is inactive." off, [siren]
"The router needs the resolver." requires, [router, resolver]
"Disk A and disk B have no more than 9 TB in all." total_at_most, [disk A, disk B], space, 9
{UNTRUSTED}"""

FORM_KINDS = "before equals not_equals at_most at_least on off requires total_at_most other".split()  # noqa: SIM905
FORMS_SCHEMA = obj(kind={"type": "string", "enum": FORM_KINDS}, names=arr(STR), property=STR, value=STR)

VAGUE = ("size", "amount", "number", "value", "reserved", "limit", "maximum", "minimum", "total")
OFF = ("off", "false", "no", "disabled")
NUMBER = re.compile(r"-?\d+(?:[ ,]\d{3})*(?:\.\d+)?")


def _name(*words: str) -> str:
    """The same for "the Gateway", "gateway" and "gateways", but not for "disk 1" and "disk 2".

    The size of the memory of a disk is the same as the memory of the disk.
    """
    found = [x for w in words for x in re.findall(r"[^\W_]+", w.lower()) if x not in ("the", "a", "an", "of")]
    found = [x for x in found if x not in VAGUE] or found
    return "_".join(sorted({stem(x[:-1] if len(x) > 3 and x[-1] == "s" else x) for x in found}))


def theory(statements: Iterable[dict]) -> Theory:
    """What the forms say together. The number of a statement is the name of its claim."""
    numbers: dict[str, None] = {}
    switches: dict[str, None] = {}
    texts: dict[str, dict[str, None]] = {}
    rules = []

    def number(*words) -> str:
        name = "n_" + _name(*words)
        numbers[name] = None
        return name

    def switch(word) -> str:
        name = "on_" + _name(word)
        switches[name] = None
        return name

    for s in statements:
        kind, names, what, value = s["kind"], [x for x in s["names"] if _name(x)], s["property"], s["value"]
        found = NUMBER.search(value)
        amount = re.sub(r"[ ,]", "", found[0]) if found else ""
        then = ""
        if kind == "before" and len(names) == 2:
            then = f"{number(names[0], 'start')} < {number(names[1], 'start')}"
        elif kind in ("equals", "not_equals") and 1 <= len(names) <= 2 and _name(what):
            sign = "==" if kind == "equals" else "!="
            if amount:
                then = f"{number(*names, what)} {sign} {amount}"
            elif _name(value):
                name = "t_" + _name(*names, what)
                texts.setdefault(name, {})[_name(value)] = None
                then = f"{name} {sign} '{_name(value)}'"
        elif kind in ("at_most", "at_least", "total_at_most") and len(names) == 1 and _name(what) and amount:
            then = f"{number(names[0], what)} {'>=' if kind == 'at_least' else '<='} {amount}"
        elif kind in ("on", "off") and len(names) == 1:
            then = f"{switch(names[0])} == {kind == 'on' and value.strip().lower() not in OFF}"
        elif kind == "requires" and len(names) == 2:
            then = f"implies({switch(names[0])}, {switch(names[1])})"
        elif kind == "total_at_most" and len(names) > 1 and _name(what) and amount:
            then = f"{' + '.join(number(n, what) for n in names)} <= {amount}"
        if then:
            rules.append(Rule(str(s["statement"]), "True", then))
    variables = [Var(n, "real") for n in numbers] + [Var(n, "bool") for n in switches]
    variables += [Var(n, "enum", tuple(v)) for n, v in texts.items()]
    return Theory(variables, rules)

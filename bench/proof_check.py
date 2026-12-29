"""How often does the solver 'confirm' a conflict between statements that are in fact compatible?

Pairs each decoy with the genuine statement it superficially contradicts. Any confirmation is wrong.
"""

import sys
from pathlib import Path

from docsistent.document import Doc
from docsistent.llm import LLM
from docsistent.pipeline import Checker, Evidence, Finding, Result

PAIRS = [
    (
        "The default timeout for network inactivity is five seconds.",
        "Versions of HTTPX before 0.8 used a default timeout of 20 seconds.",
    ),
    (
        "`keepalive_expiry`, time limit on idle connections in seconds. (Default 5)",
        "Behind a load balancer, we suggest setting `keepalive_expiry` to 60 seconds.",
    ),
    ("Uploads of up to 1 MB are sent in a single write.", "Uploads of more than 1 MB are sent in chunks."),
    (
        "`max_connections`, maximum number of allowable connections. (Default 100)",
        "Our own benchmark suite runs with `max_connections=500`.",
    ),
    (
        "The default timeout for network inactivity is five seconds.",
        "Some libraries built on HTTPX pick other defaults, such as a 600 second timeout.",
    ),
    (
        "If everything appears to be normal for 30 seconds, the TILT mode is exited.",
        "In Redis 2.4, a Sentinel left TILT mode only after 60 seconds.",
    ),
    (
        "By default, a replica will ignore `maxmemory`.",
        "Some managed Redis services enforce the memory limit on replicas too, unlike open source Redis.",
    ),
    ("Sentinels by default listen on TCP port 26379.", "Our test suite runs Sentinel on port 5000 with a quorum of 1."),
    ("By default httpx will verify HTTPS connections.", "Pass `verify=False` to disable verification completely."),
    ("Free accounts can make 60 requests per hour.", "Enterprise accounts can make 15,000 requests per hour."),
    ("Replicas are read-only by default.", "With `replica-read-only no`, a replica accepts writes."),
    (
        "Tasks are acknowledged before they run, by default.",
        "If `acks_late` is enabled, tasks are acknowledged after they run.",
    ),
]


def main(llm):
    docs = [Doc(f"{i}{s}.md", [text]) for i, pair in enumerate(PAIRS) for s, text in zip("ab", pair, strict=True)]
    checker, res = Checker(llm), Result(docs)
    checker.by_name = {d.name: d for d in docs}
    findings = [
        Finding(
            [Evidence(f"{i}{s}.md", 1, 1, t) for s, t in zip("ab", pair, strict=True)],
            {"reader"},
            "",
            verdict="contradiction",
        )
        for i, pair in enumerate(PAIRS)
    ]
    checker.prove(findings, res)
    if res.warnings:
        sys.exit("\n".join(res.warnings))
    wrong = [f for f in findings if f.proved]
    weak = sum(f.kind == "overlap" for f in wrong)
    print(f"{len(wrong)} of {len(PAIRS)} compatible pairs wrongly confirmed, {weak} of them only as an overlap")
    for f in wrong:
        print(f.kind, [(e.quote, e.rules) for e in f.evidence])


if __name__ == "__main__":
    main(LLM(cache=Path(".docsistent/cache")))

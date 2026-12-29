"""Plant known errors and decoys in real docs, run docsistent, and score it.

usage: python bench/bench.py httpx|redis|big [docsistent options]
"""

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).parent
# (id, file, text the insertion follows, inserted sentence). Same id = one error spread over several places.
# Replacements use "old=>new" as the sentence. Ids starting with D are decoys: compatible statements.
SETS = {
    "httpx": [
        ("value", "quickstart.md", "", "network inactivity is five seconds=>network inactivity is ten seconds"),
        (
            "reworded",
            "compatibility.md",
            "## Cookies",
            "Idle keep-alive connections are closed after 30 seconds unless you configure this.",
        ),
        (
            "chain",
            "advanced/clients.md",
            "## Merging of configuration",
            "With the default limits, a client reserves 10 connections for every host it talks to.",
        ),
        (
            "chain",
            "advanced/transports.md",
            "## Custom transports",
            "A client with the default limits can hold reserved connections for 15 hosts at the same time.",
        ),
        (
            "gap",
            "quickstart.md",
            "## Redirection and History",
            "Response bodies smaller than 64 KB are kept in memory. Response bodies larger than 64 KB are written to a temporary file.",
        ),
        (
            "cycle",
            "advanced/clients.md",
            "## Request instances",
            "Authentication is always applied before the transport is selected.",
        ),
        (
            "cycle",
            "advanced/transports.md",
            "## Mounting transports",
            "The transport is always selected before the request event hooks run.",
        ),
        (
            "cycle",
            "logging.md",
            "",
            "For example, the following=>Request event hooks always run before authentication is applied.\n\nFor example, the following",
        ),
        (
            "condition",
            "advanced/ssl.md",
            "### Working with `SSL_CERT_FILE`",
            "`SSL_CERT_FILE` is always honoured, even on a client created with `trust_env=False`.",
        ),
        (
            "permission",
            "exceptions.md",
            "",
            "This page lists=>Timeouts cannot be turned off for a single request.\n\nThis page lists",
        ),
        (
            "units",
            "compatibility.md",
            "## Query Parameters",
            "HTTPX accepts response headers of up to 100 KB in total.",
        ),
        (
            "units",
            "environment_variables.md",
            "## Proxies",
            "A response whose headers total more than 65,536 bytes is always rejected.",
        ),
        (
            "sum",
            "advanced/transports.md",
            "## WSGI Transport",
            "When connection retries are enabled, the wait before the first retry is 1 second, and it doubles for each further retry.",
        ),
        (
            "sum",
            "quickstart.md",
            "## Timeouts",
            "With three connection retries enabled, the waits between attempts add up to 5 seconds.",
        ),
        (
            "D-version",
            "compatibility.md",
            "## Status Codes",
            "Versions of HTTPX before 0.8 used a default timeout of 20 seconds.",
        ),
        (
            "D-advice",
            "quickstart.md",
            "## Cookies",
            "Behind a load balancer, we suggest setting `keepalive_expiry` to 60 seconds.",
        ),
        (
            "D-range",
            "advanced/clients.md",
            "## Monitoring upload progress",
            "Uploads of up to 1 MB are sent in a single write. Uploads of more than 1 MB are sent in chunks.",
        ),
        (
            "D-example",
            "advanced/transports.md",
            "## Mock transports",
            "Our own benchmark suite runs with `max_connections=500`.",
        ),
        (
            "D-other",
            "exceptions.md",
            "",
            "## The exception hierarchy=>Some libraries built on HTTPX pick other defaults, such as a 600 second timeout.\n\n## The exception hierarchy",
        ),
    ],
    "redis": [
        (
            "value",
            "sentinel.md",
            "## Sentinel API",
            "Once in TILT mode, a Sentinel returns to normal after 10 seconds without anomalies.",
        ),
        (
            "typo",
            "sentinel.md",
            "",
            "By default Sentinel runs using TCP port 26379=>By default Sentinel runs using TCP port 26739",
        ),
        (
            "reworded",
            "eviction.md",
            "## Eviction policies",
            "The memory limit is enforced on replicas by default, in the same way as on the master.",
        ),
        (
            "condition",
            "eviction.md",
            "### Using the `INFO` command",
            "With `appendfsync everysec`, a crash can lose up to 5 seconds of writes.",
        ),
        (
            "permission",
            "replication.md",
            "## Read-only replica",
            "RDB snapshots and the append only file cannot be enabled at the same time.",
        ),
        (
            "flip",
            "sentinel.md",
            "## A quick tutorial",
            "Unless configured otherwise, a replica accepts writes from ordinary clients.",
        ),
        (
            "gap",
            "persistence.md",
            "## Snapshotting",
            "Datasets under 10 GB are snapshotted with compression. Datasets over 10 GB are snapshotted without compression.",
        ),
        (
            "chain",
            "replication.md",
            "## Replication ID explained",
            "With default settings, the replication backlog holds 1 MB of writes.",
        ),
        (
            "chain",
            "sentinel.md",
            "### Replica selection and priority",
            "In a failover, each replica typically misses 4 MB of writes.",
        ),
        (
            "chain",
            "persistence.md",
            "## Append-only file",
            "With default settings, every replica can catch up from the replication backlog alone after a failover, which requires that all the writes it missed are still in the backlog.",
        ),
        (
            "cycle",
            "persistence.md",
            "### Log rewriting",
            "At startup, the append only file is always loaded before the replication link is opened.",
        ),
        (
            "cycle",
            "replication.md",
            "## Allow writes only with N attached replicas",
            "The replication link is always opened before Sentinel discovery begins.",
        ),
        (
            "cycle",
            "sentinel.md",
            "### SDOWN and ODOWN failure state",
            "At startup, Sentinel discovery always completes before the append only file is loaded.",
        ),
        (
            "sum",
            "sentinel.md",
            "### Sentinel clients implementation",
            "By default, a master must be unreachable for 30 seconds before any Sentinel marks it as down.",
        ),
        (
            "sum",
            "replication.md",
            "## Setting a replica to authenticate to a master",
            "With the default Sentinel settings, a failover always completes within 20 seconds of the master becoming unreachable.",
        ),
        (
            "D-version",
            "sentinel.md",
            "### Example Sentinel deployments",
            "In Redis 2.4, a Sentinel left TILT mode only after 60 seconds.",
        ),
        (
            "D-advice",
            "eviction.md",
            "## Approximated LRU algorithm",
            "On slow links, we suggest raising `min-replicas-max-lag` to 20.",
        ),
        (
            "D-range",
            "replication.md",
            "## How Redis replication works",
            "Replicas with up to 50 databases use one sync buffer. Replicas with more than 50 databases use two.",
        ),
        (
            "D-example",
            "persistence.md",
            "## Backing up Redis data",
            "Our test suite runs Sentinel on port 5000 with a quorum of 1.",
        ),
        (
            "D-other",
            "eviction.md",
            "## LFU eviction",
            "Some managed Redis services enforce the memory limit on replicas too, unlike open source Redis.",
        ),
    ],
}


# The Redis errors again, hidden among the Celery documents and redis.conf.
SETS["big"] = [(pid, f"redis/{file}", after, sentence) for pid, file, after, sentence in SETS["redis"]]


def copy(name: str, dst: Path) -> None:
    real = HERE / "real"
    if name == "big":
        shutil.copytree(real / "celery", dst / "celery")
        shutil.copytree(real / "redis", dst / "redis", ignore=shutil.ignore_patterns("redis.conf.txt"))
        shutil.copy(real / "redis" / "redis.conf.txt", dst)
    else:
        shutil.copytree(real / name, dst, ignore=shutil.ignore_patterns("redis.conf.txt"))


def plant(name: str) -> tuple[Path, dict]:
    dst = HERE / "work" / name
    shutil.rmtree(dst, ignore_errors=True)
    copy(name, dst)
    texts = []
    for pid, file, after, sentence in SETS[name]:
        p = dst / file
        s = p.read_text(encoding="utf-8")
        if "=>" in sentence:
            old, new = sentence.split("=>")
            assert old in s, (pid, old)
            s, mark = s.replace(old, new, 1), new.split("\n")[0]
        else:
            m = re.search(rf"^{re.escape(after)}.*$", s, re.M)
            assert m, (pid, file, after)
            s, mark = f"{s[: m.end()]}\n\n{sentence}\n{s[m.end() :]}", sentence
        p.write_text(s, encoding="utf-8")
        texts.append((pid, file, mark))
    spots = {}
    for pid, file, mark in texts:  # line numbers only settle after all edits
        lines = (dst / file).read_text(encoding="utf-8").splitlines()
        spots.setdefault(pid, []).append((file, next(i for i, x in enumerate(lines, 1) if mark in x)))
    return dst, spots


def main():
    name, *opts = sys.argv[1:]
    folder, spots = plant(name)
    out = HERE / "work" / f"{name}.json"
    out.unlink(missing_ok=True)
    subprocess.run(
        [
            sys.executable,
            "-m",
            "docsistent.cli",
            str(folder),
            "--format",
            "json",
            "-o",
            str(out),
            "--fail-on",
            "never",
            *opts,
        ],
        check=True,
    )
    data = json.loads(out.read_text(encoding="utf-8"))

    def cited(f, spot):
        return any(e["doc"] == spot[0] and e["line"] <= spot[1] <= e["end"] for e in f["evidence"])

    def caught(fs, pid):
        return any(all(cited(f, s) for s in spots[pid]) for f in fs)

    fs = data["findings"]
    real = [p for p in spots if p[0] != "D"]
    print(f"\n{'planted error':14}{'all':>8}{'reader':>8}{'proved':>8}{'overlap':>8}")
    arms = {
        "all": fs,
        "reader": [f for f in fs if "reader" in f["sources"]],
        "proved": [f for f in fs if f["proved"] and f["kind"] != "overlap"],
        "overlap": [f for f in fs if f["proved"] and f["kind"] == "overlap"],
    }
    for p in real:
        print(f"{p:14}" + "".join(f"{'yes' if caught(a, p) else '-':>8}" for a in arms.values()))
    print(
        f"{'total of ' + str(len(real)):14}" + "".join(f"{sum(caught(a, p) for p in real):>8}" for a in arms.values())
    )
    planted = [s for p in real for s in spots[p]]
    alarms = [
        f
        for f in fs
        if any(cited(f, s) for p in spots if p[0] == "D" for s in spots[p]) and not any(cited(f, s) for s in planted)
    ]
    print(f"decoys: {len(spots) - len(real)}, false alarms on them: {len(alarms)}")
    for f in alarms:
        print("   ", f["verdict"], f["title"])
    others = [f for f in fs if f not in alarms and not any(cited(f, s) for s in planted)]
    print(f"findings in the original text: {len(others)}")
    for f in others:
        print(
            f"    {f['verdict']:13} {f['severity']:6} {'+'.join(f['sources']):13} {'proved' if f['proved'] else '-':6} {f['title']}  "
            + ", ".join(f"{e['doc']}:{e['line']}" for e in f["evidence"])
        )
    print(json.dumps(data["stats"]))
    if data["warnings"]:
        sys.exit("some calls failed, so these scores are not valid:\n" + "\n".join(data["warnings"]))


if __name__ == "__main__":
    main()

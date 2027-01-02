# Contributing

## Setup

```sh
git clone https://github.com/ninja7v/docsistent && cd docsistent
uv run pytest                  # offline, no AI calls
uv run ruff format             # format the code
uv run ruff check --fix        # find mistakes, fix the simple ones
```

CI always runs `ruff format --check`, `ruff check` and the tests about the README.
The other tests run only when code, dependencies or the workflow changed: on Linux with every supported Python, on Windows and macOS with the newest.
Settings are in `pyproject.toml`.

## Benchmarks

**Free**, without AI calls:

```sh
sh bench/fetch.sh                          # download the benchmark documents
uv run python bench/models.py              # are the limits and prices of the models still right?
uv run python bench/recall.py huge 200000  # does the search find related excerpts? Needs saved answers
```

**These cost money:**

```sh
uv run python bench/labelled.py fetch      # free; then before, after, articles or proof instead of fetch
uv run python bench/pictures.py            # shows how to make and check documents with pictures
uv run python bench/pictures_real.py       # the same with real pictures
uv run python bench/bench.py redis         # or httpx, big, huge; add --backend for another model
```

Prices are in the tables of [the results](docs/results.md), and the rules for new ones in [Measuring](docs/benchmarks.md).

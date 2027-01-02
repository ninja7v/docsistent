# In GitHub Actions

This shows the findings in the pull request, through code scanning (free for public repositories).

```yaml
name: docs
on:
  pull_request:
    paths: ["docs/**"]
permissions:
  contents: read
  security-events: write
jobs:
  docsistent:
    if: github.event.pull_request.head.repo.full_name == github.repository
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1  # v7.0.1
      - uses: ninja7v/docsistent@2b9ad6aee1e0c298eb4c8d5fc4ccb6c647bf2d2f
        with:
          args: docs/
        env:
          ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}
```

- **The key** is a repository secret, which GitHub does not give to pull requests from forks.
- **Another provider:** the example uses the Claude API. Replace the key, and add `--backend` and `--model` to `args`.
- **`args`** takes what you would write on the command line, without quotes around it.
- **Only show findings:** the step fails if there are any; `--fail-on never` prevents that.
- **Private repository without code scanning:** add `upload: "false"` below `args`. The step then only passes or fails.
- **Links only:** `--mode links` needs no key.
- **Saved answers**, which quote your documents, are kept in the cache of the repository between runs, so unchanged documents cost nothing.
- It runs on Linux and macOS.

## Why the long numbers?

Both actions are named by the full number of a commit, because they run where your key is: a branch or a tag can be changed later.
To update, look at what changed and put in the number of a newer [commit](https://github.com/ninja7v/docsistent/commits/main).

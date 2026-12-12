# AGENTS.md

Instructions for AI coding agents in this repository. People read [CONTRIBUTING.md](CONTRIBUTING.md); this is the agent's version.

## Your lane

You propose changes. People approve and merge them.

- Work on a branch in your fork and open a pull request into main.
- Never push to main, approve a pull request or merge one. Your account cannot, and you should not try.
- Start the description with "Opened by an AI agent for" and the GitHub name of the person you work for. Your account cannot add labels or request reviewers. GitHub asks the code owners to review on its own.

## Setup and checks

```bash
pip install -r requirements-dev.txt
ruff check . && ruff format --check .
python src/pipeline.py         # must exit 0
pytest                         # must pass
python scripts/crosscheck.py   # must print ALL SAME
```

Paste the last lines of the pipeline and pytest output into the pull request.

## Rules

- Do not edit anything in `data/raw/`. It is the client's extract.
- Do not edit `.github/`, `AGENTS.md`, `CONTRIBUTING.md`, `pyproject.toml` or `.pre-commit-config.yaml` unless the task asks for it. They set the checks and the review rules, and the lead reviews every change to them.
- Do not change an expected number in `tests/` to make a test pass. If your change moves an answer, a count or a total, say so in the pull request title and explain why. A person decides.
- Do not fix a data problem silently. Add an exclusion reason or a flag in `src/cleaner.py`.
- In `src/`, every date, path, rule and threshold lives in `src/config.py`. Do not hard code one anywhere else in `src/`.
- Do not add a dependency without giving the reason in the pull request.
- Keep `scripts/crosscheck.py` free of imports from `src/`. It is the independent second opinion, so it keeps its own copies of the extract date, the Q1 window, the return rate flag, the region fill and the Census regions. If you change one in `src/config.py` on purpose, change its copy too, so the two keep computing the same thing.

## Map

| Path | What it does |
|---|---|
| `src/pipeline.py` | Runs every step, writes the run manifest and sets the exit code |
| `src/profiler.py` | Profiles each file as delivered |
| `src/cleaner.py` | Column contract, parsing, one exclusion reason per rejected row |
| `src/loader.py` | Star schema DDL and the load |
| `src/analytics.py` | The five answers, in SQL |
| `src/config.py` | Every date, path, rule and threshold |
| `tests/` | Golden answers, cleaning rules, the input contract and the README's figures |
| `scripts/crosscheck.py` | Recomputes every answer in plain pandas |

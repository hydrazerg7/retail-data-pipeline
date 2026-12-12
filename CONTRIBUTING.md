# Contributing

How four engineers, a lead and an AI agent change this pipeline without breaking its numbers.

## One-time setup

```bash
python -m venv .venv                  # Python 3.11, the version in .python-version
source .venv/bin/activate             # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt   # requirements.txt plus ruff and pre-commit, at the exact versions in constraints.txt
pre-commit install                    # ruff checks and formats every commit
```

Every laptop and CI install the same versions, so everyone gets the same answers.

## Before you push

```bash
python src/pipeline.py         # exit 0. 1: rows or money do not reconcile. 2: an input file broke its contract
pytest                         # golden answers, cleaning rules and every README figure from Answers to Reconciliation
python scripts/crosscheck.py   # recomputes every answer in plain pandas
```

## How a change reaches main

1. Branch from main and open a pull request. The template asks whether any number moved.
2. CI runs three jobs. `checks` runs ruff, the pipeline, the tests and the cross-check on the pinned versions. `newest-versions` runs the challenge's three commands word for word on the newest versions `requirements.txt` allows. `oldest-versions` runs the tests on the oldest ones, on Python 3.10, the oldest the challenge allows. CI also runs every Monday, so a new release that breaks the build shows up without a commit.
3. A code owner approves (`.github/CODEOWNERS`). Changes to the rules in `src/config.py`, the golden answers or the raw data go to the lead.
4. A person merges, using squash merge, so main reads as one commit per change.

The repo admin sets this up once, as a ruleset on main:

- Require a pull request before merging, with 1 approval and a review from code owners.
- Dismiss stale approvals when new commits are pushed, and require approval of the most recent push.
- Require the status checks `checks`, `newest-versions` and `oldest-versions` to pass.
- Block force pushes and deletion of main.

## When a number moves

A change that moves an answer, a count or a total is a business decision, not a refactor.
Update the golden test in `tests/test_pipeline.py` and the README in the same pull request, and say why in its description.
`tests/test_readme.py` fails until every README figure from Answers to Reconciliation matches the new run.

## Data rules

- Never edit `data/raw/`. It is the client's extract, and the tests compare its hashes.
- Never fix a data problem silently. Give the row an exclusion reason or a flag in `src/cleaner.py`, so it shows in `excluded_rows` and in the reconciliation.
- A new or renamed column means a deliberate change to `EXPECTED_COLUMNS` in `src/config.py`. Until then the pipeline stops with exit code 2.
- `output/run_manifest.json` records each run's input hashes, settings, a hash of `src/config.py` and library versions. When two people get different numbers, compare manifests first.

## AI agents and bots

Agents and bots propose. People approve and merge.

- The agent has its own GitHub account with read access only. It works in its own fork, runs the checks above and opens a pull request that says an agent opened it. GitHub asks the code owners to review it on its own. Its rules are in [AGENTS.md](AGENTS.md).
- GitHub counts approvals only from people with write access, and read access cannot merge. Every agent change waits for a person.
- CI on a pull request from a fork gets a read-only token and no secrets.
- In Settings, Actions, set approval for fork pull request workflows to "Require approval for first-time contributors". A person then approves the agent's first CI run.
- Dependabot opens grouped update pull requests each month for the GitHub actions and Python packages. They take the same path to main.

## Updating pinned versions

In a fresh virtual environment:

```bash
pip install -r requirements.txt ruff pre-commit   # the newest versions the ranges allow
python src/pipeline.py && pytest && ruff check . && ruff format --check .
pip freeze > constraints.txt
```

Set `rev` for ruff in `.pre-commit-config.yaml` to the new ruff version, then open a pull request like any other.

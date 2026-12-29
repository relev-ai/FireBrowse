# Contributing to FireBrowse

Thanks for your interest in improving FireBrowse.

## Getting set up

FireBrowse targets Python 3.12 and uses pyproject.toml for packaging.

```sh
git clone https://github.com/relev-ai/FireBrowse
cd FireBrowse
python -m venv .venv && source .venv/bin/activate
pip install -e .[dev]
cp .env.example .env
```

The unit and contract tests run anywhere (no KVM required):

```sh
ruff check .
python -m pytest
```

Tests marked integration or kvm build or boot the Firecracker image and are
skipped unless Docker and KVM are available.

## Workflow

1. Open an issue first for anything larger than a typo.
2. Create a focused branch off main.
3. Keep one logical change per commit with an imperative message.
4. Run ruff check . and python -m pytest before opening a pull request.
5. Link the issue and describe what changed and why.

## Coding conventions

- Line length 100, lint via ruff (target-version = py312).
- Application modules live in src/ and import each other as top-level modules
(api, runner, models, and so on); keep that import layout intact.
- Never commit secrets. Options are documented in .env.example; real values
live only in a local, git-ignored .env.

## Pull requests

CI runs lint, unit tests and an API image smoke test on every pull request. A
maintainer reviews before merge. main is the default branch.

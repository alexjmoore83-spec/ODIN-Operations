# Contributing

Thanks for your interest. This is a small, security-sensitive project; the rules below keep it safe and reproducible.

## Ground rules

1. **No live collection, paid API calls or real credentials in tests.** The suite is hermetic (`tests/conftest.py` redirects every
   path to a temporary directory and forces the mock AI provider). Keep it that way.
2. **Never weaken a safeguard to make a test pass.** If a test fails, find the cause. New safeguards need a test that fails without them
   (see `scripts/_mutation_check_audit.py` for how defects are injected to prove tests bite).
3. **Do not commit** `.env`, databases (`*.db`), backups, credentials, screenshots of private data, or collected third-party article
   text. `.gitignore` covers the usual cases.
4. **Respect the analytical caveats.** Coordination indicators are indicators, not findings; AI text is never primary evidence. Do
   not change analytical definitions without updating `docs/COORDINATION_DETECTOR_DESIGN.md` and evaluating on **fresh** data.

## Setup and checks

```
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.lock
.venv/bin/python -m pip install -e . --no-deps && .venv/bin/python -m pip install pytest
.venv/bin/python -m pytest -q -p no:cacheprovider        # full suite
.venv/bin/python scripts/check_static_integrity.py       # syntax, imports, annotations
```

Dependency changes: follow `DEPENDENCY_AND_SUPPLY_CHAIN.md` (re-lock, `pip-audit`, full suite).

## Pull requests

* One logical change per PR, with tests and any documentation it affects.
* State what you ran and the result. Do not claim a check passed unless you ran it.
* Security issues: see `SECURITY.md` (do not open a public issue).

## Licence of contributions

By contributing you agree that your contribution is licensed under the project's MIT licence (see `LICENSE`).

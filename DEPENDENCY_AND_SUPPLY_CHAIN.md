# Dependency and Supply-Chain Notes

Generated 2026-10-11. Files: `requirements.lock`, `docs/supply_chain/sbom.cyclonedx.json`, `docs/supply_chain/LICENSES.md`.

## 1. What is pinned

* `requirements.lock` - 56 direct and transitive packages pinned to exact versions. The full test suite passed on exactly
  these versions and `pip-audit` reported no known vulnerabilities on the day it was generated.
* `requirements.txt` / `pyproject.toml` - minimum versions (floors) only; they were raised to patched releases.
* The running application uses `.venv` (Python 3.14.3 here; the project declares 3.11+ but **3.11 / 3.12 / 3.13 were not
  tested in this environment**).

## 2. Install exactly what was tested

```
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.lock
.venv/bin/python -m pip install -e . --no-deps
```

## 3. Refresh procedure (do this at least monthly, and on any security advisory)

```
python3 -m venv /tmp/fresh && /tmp/fresh/bin/python -m pip install -r requirements.txt     # newest allowed versions
/tmp/fresh/bin/python -m pip freeze --exclude-editable > /tmp/new.lock                       # review the diff by eye
python3 -m venv /tmp/auditvenv && /tmp/auditvenv/bin/python -m pip install pip-audit cyclonedx-bom pip-licenses
/tmp/auditvenv/bin/pip-audit --local --python /tmp/fresh/bin/python                          # must report no known vulnerabilities
cp /tmp/new.lock requirements.lock                                                           # keep the 4-line header
.venv/bin/python -m pip install -r requirements.lock && .venv/bin/python -m pytest -q        # full suite must be green
/tmp/auditvenv/bin/cyclonedx-py environment .venv --of JSON -o docs/supply_chain/sbom.cyclonedx.json
/tmp/auditvenv/bin/pip-licenses --python .venv/bin/python --format=markdown --with-urls > docs/supply_chain/LICENSES.md
```

`pip-audit` queries a public vulnerability service, so it needs network access. It sends package names and versions,
not project data. It is a manual, owner-run step; automated tests never make network calls.

## 4. Licence inventory (62 installed packages)

All permissive: MIT, BSD (2/3-clause), Apache-2.0, PSF-2.0, MIT-CMU (Pillow), with these notes for legal review:

* `certifi` - **MPL-2.0** (weak copyleft, file-level). Unmodified use as a dependency is normally acceptable; confirm with counsel
  if you redistribute a modified copy.
* `numpy` - a composite expression (BSD-3-Clause, 0BSD, MIT, Zlib, CC0-1.0) covering bundled components.
* No GPL/AGPL/LGPL packages were reported. This is an automated metadata reading, not a legal opinion; some package metadata
  is imprecise.

The project's own `LICENSE` is **MIT, copyright (c) 2026 Alex** (decided by the owner 2026-10-11; `pyproject.toml` declares
`license = "MIT"`, verified by building a wheel whose metadata shows `License-Expression: MIT`). All dependency licences above are
compatible with distributing the project under MIT; `certifi` (MPL-2.0) stays under its own licence as an unmodified dependency.

## 5. Software bill of materials

`docs/supply_chain/sbom.cyclonedx.json` is CycloneDX 1.6 listing 62 components with versions (60 carry licence data;
**none carry file hashes**, because pip's installed-package metadata does not record them). Regenerate after every
dependency change. It is not cryptographically signed.

## 6. What is not covered

* No dependency-confusion protection beyond exact pins (no `--require-hashes` lock). Adding hashes is a recommended hardening step.
* No automated scheduled audit (see `.github/workflows/ci.yml`, which is written but has **not been run** here).
* The macOS app bundle is built from `requirements.lock`; it has not been scanned by a third-party vulnerability scanner.
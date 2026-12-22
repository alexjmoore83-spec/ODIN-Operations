# ODIN Operations for Mac (Apple Silicon)

A self-contained macOS app: double-click, get a window. No login, no Docker, no Terminal, no Python install, no internet.

## Install

1. Open `ODIN-Operations-<version>-arm64.dmg` and drag **ODIN Operations** to **Applications**.
2. First launch only: right-click the app, choose **Open**, then **Open** again.

Why step 2: the app is free and open source, so it is signed *ad hoc* rather than with a paid Apple Developer ID, and it is not
notarized. macOS asks once whether you trust it. If it still refuses: **System Settings → Privacy & Security → Open Anyway**.

Requirements: Apple Silicon (M1 or newer), macOS 12 or later. Intel Macs are not supported by this build.

## First run

The app opens straight to an **empty workspace** with no account, no password and no sample projects. Go to **Investigations → New
investigation** to start. To explore with synthetic demo data instead, run `scripts/seed_demo_data.py` from a source checkout against
an empty database.

## How it works

Streamlit, the UI framework, needs a small web server. The app runs one **inside itself**: its own copy of Python starts the server on
`127.0.0.1` (this Mac only, never the network, on a random free port), shows it in a native window, and **stops it when you quit**.
Nothing is installed outside the app except your data folder.

## Your data

`~/Library/Application Support/ODIN Operations/` (private to your macOS user):

* `data/operational.db`: your investigations, evidence and findings
* `exports/`: reports and case bundles you export
* `logs/server.log`: the app's log

**Back this folder up** to keep your work: there is no automatic backup. Delete it to start completely fresh.

## Fixed safety settings in the desktop app

Collection kill switch **on** (no live web collection), AI provider **mock** (offline), external translation **off**, loopback only.
Online AI keys are cleared even if they are set in your shell. These cannot be changed from the window or a settings file, which is
what makes the app fully offline. To use live collection or an online AI provider, run from source (see `README.md`).

## Uninstall

Drag the app to the Trash. Delete the data folder above to remove your work too (copy it first if you might want it back).

## Build it yourself

```
sh packaging/macos/build_app.sh              # dist/ODIN Operations.app and dist/ODIN-Operations-<version>-arm64.dmg
sh packaging/macos/build_app.sh --install    # same, then asks before copying to /Applications
```

Needs Apple Silicon, the Xcode command-line tools and `uv` (to fetch Python and the pinned dependency set from `requirements.lock`).
The build needs internet once; the result does not. The app icon is `packaging/macos/icon.svg` (rendered to `icon_1024.png`).

## Limits

Everything in `KNOWN_LIMITATIONS.md` applies: single user, analytics not validated on real data, not a production system. There is no
login, so the app relies on your Mac's own security: use FileVault and a screen lock.

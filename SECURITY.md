# Security Policy

## Supported versions

This is an early-release (v0.1) project maintained by one person. Only the latest commit on `main` receives security fixes.
There is no service-level agreement.

## Reporting a vulnerability

**Please do not open a public issue for a security problem.**

Use GitHub's private vulnerability reporting ("Security" tab, "Report a vulnerability") on the repository, once it is published.
If that is unavailable, open an issue that says only "security contact requested" (no details) and the maintainer will arrange a
private channel.

Please include what you found, how to reproduce it, and the version/commit. Expect an acknowledgement within about a week; this is a
volunteer project, so no fixed fix time is promised. Credit is given if you want it.

## Scope

In scope: the optional sign-in layer and sessions, case-level authorization, the REST API, evidence/report integrity, the collection kill switch
and outbound-network controls, the audit trail, and secret handling.
Out of scope: the intended local-beta limitations listed in `KNOWN_LIMITATIONS.md` (including open access by design on loopback), and
findings that need an already-compromised workstation.

## Safe handling reminders for operators

* Never commit `.env`, a database, a backup or a credentials file. `.gitignore` excludes them; check `git status` before every commit.
* If you turn sign-in on, rotate the signing key and passphrases whenever you suspect exposure.
* The platform is designed for one workstation on loopback, with **no login by default**. Never expose it to a network without turning sign-in on. See `KNOWN_LIMITATIONS.md` before any other deployment.

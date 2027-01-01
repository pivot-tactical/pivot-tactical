# Security policy

## Reporting a vulnerability

Please report security problems privately, not in a public issue or pull
request. Use GitHub's private reporting form:

**[Report a vulnerability](https://github.com/pivot-tactical/pivot-tactical/security/advisories/new)**

(also under the repository's **Security** tab, **Report a vulnerability**).
Only the maintainer sees the report. Include what you found, how to reproduce
it, and what an attacker could do with it.

This is a one-person project, so replies come on a best-effort basis. You
should hear back within a week. Once a fix ships, the advisory is published
with credit to you, unless you'd rather stay anonymous.

## Supported versions

Only the latest stable release is supported. Fixes ship as a new release, which
installations are offered from **Settings → Updates**; older releases are not
patched. Dev prereleases (`-dev.N`) are for testing and get no separate fixes.

## Scope

The PIVOT server, web client, installer and update mechanism in this
repository, including the update signature checks. PIVOT is meant to run on a
trusted LAN; a report that depends on exposing it to the internet is still
welcome, but is judged with that in mind.

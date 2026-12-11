# Security policy

## Supported versions

| Version | Supported |
|---|---|
| 1.0.x | Yes |
| < 1.0 | No (unreleased history) |

## What the plugin does to a CTFd instance

Fixed Dynamic is a challenge type plugin. It adds one table,
`fixed_dynamic_awarded_values`, a `Solves` insert/delete listener and a set of
replacement score-aggregation functions. It reads and writes the same rows as
CTFd core; it does not open network connections, spawn processes, evaluate user
input or serve user-supplied files.

The admin form accepts numbers only. `initial`, `decay` and `minimum` are
parsed with `int()`, `minimum > initial` is refused, and the values are
validated again server-side, so a crafted request cannot store SQL, a negative
value or a string where an integer is expected.

## Reporting a vulnerability

Please do not open a public issue for a vulnerability. Use GitHub's private
vulnerability reporting on
<https://github.com/reneget/CTFd_better_dynamic_score/security/advisories/new>
or email the maintainer listed in the repository profile.

Include the CTFd version, the plugin version, the request or sequence of actions
that reproduces the problem, and the impact you expect. A first response is
targeted within seven days.

## Scope

- **In scope:** score manipulation that survives the snapshot, an admin
  privilege bypass through the challenge forms, SQL injection, a crash that
  takes a page down for every user.
- **Out of scope:** the behaviour of CTFd core or its themes, issues that
  require an already-compromised administrator account, and self-XSS.

## Disclosure

A fix is released before the report is published. Credit is given in the
release notes unless you ask to stay anonymous.

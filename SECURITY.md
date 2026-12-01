# Security

`hermes-codekit` is pre-1.0. Only the latest `main` receives fixes.

## Report a vulnerability

Report it privately through GitHub's private vulnerability reporting:
<https://github.com/butshouldwe/hermes-codekit/security/advisories/new>.
Do not open a public issue for a vulnerability.

Include the affected function, the input or sequence that triggers the
problem, and what it lets a caller or a concurrent process do.

## Scope

In scope: a helper that bypasses Hermes tool guards when it runs in a cell,
an edit that loses or corrupts another writer's bytes, `exact=True` output
that differs from what the command printed, and a parser that returns a
value different from `yaml.safe_load` instead of raising.

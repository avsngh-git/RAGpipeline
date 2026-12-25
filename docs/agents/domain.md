# Domain docs

## Read order

1. Read `docs/design.md`.
2. Read root `CONTEXT.md`, when present, for domain terminology.
3. Read relevant accepted ADRs under `docs/adr/`.

Follow "Changing something" in the design page.
Surface conflicts explicitly; resolve them before implementing a conflicting
decision.

## Layout

Use one root `CONTEXT.md` and one `docs/adr/` directory.

If domain documents are absent, proceed without creating placeholders.
Use the domain-modeling skill to record terminology and decisions as they
are resolved.

## Vocabulary and decisions

Use glossary terms consistently in code, tests, plans, and issues.
Flag missing concepts for domain modeling.

The design page has the overall picture. Domain documents add terminology and
decisions without repeating it.

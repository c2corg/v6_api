# Notes for Claude

## Commit messages and pull request titles

Use [Conventional Commits](https://www.conventionalcommits.org/) for every
commit message and every pull request title:

    <type>(<scope>): <subject>

- `type` is one of `feat`, `fix`, `perf`, `refactor`, `test`, `docs`,
  `build`, `ci`, `chore`, `style`. Add `!` after the type or scope for a
  breaking change (`feat(api)!: ...`).
- `scope` is optional: the area touched, in lower case (`openapi`, `jobs`,
  `partners`, `routes`, `rate-limiting`, ...).
- `subject` is in the imperative, lower case, with no final period.
- Add the issue number at the end when there is one: `(#1234)`.

Examples from this repository:

    feat(jobs): show the progress of the partner outings backfill
    fix(partners): skip a GPX file another run stored while it was downloaded
    perf(routes): run the route suggestion query without JIT

## Branch names

Give branches names a `feature/` prefix for a new
feature or a change, or `fix/` for a fix (other prefixes are allowed), then a short kebab-case topic:
`feature/openapi-users-responses`, `fix/feed-pagination`.

## Pull requests

Open the pull request as a draft while still pushing to it, and mark it ready
for review when done: CI and CodeQL do not run on drafts.

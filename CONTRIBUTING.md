# Contributing guide

## Branch structure

| Branch | Purpose |
|---|---|
| `main` | Released, stable version. No direct commits; only release merges from `develop`. Every merge gets a `vX.Y.Z` tag. |
| `develop` | Integration branch. Feature branches are merged here via pull request. |
| `feature/<short-name>` | New feature. Branched from `develop`. |
| `fix/<short-name>` | Bug fix. Branched from `develop`. |
| `hotfix/<short-name>` | Urgent fix to a release. Branched from `main`, merged into both `main` and `develop`. |

## Commit messages

[Conventional Commits](https://www.conventionalcommits.org/) format:

```
feat(lobby): change bot difficulty in custom games
fix(chat): old chat room was used after the lobby changed
docs(api): document the /api/bots endpoint
refactor(lcu): split out request retry logic
```

Types: `feat`, `fix`, `refactor`, `docs`, `test`, `chore`, `perf`, `style`.

## API changes

The mobile app relies on the contract in `docs/API.md`. Removing a field or changing its
meaning is a **breaking change**: add the new field first, and remove the old one once the
app has been updated. Every API change updates `docs/API.md` in the same PR.

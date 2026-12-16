# Branching and releases

Ecoa follows a Git Flow style model.

| Branch | Purpose | Created from | Merges into |
|---|---|---|---|
| `main` | Released code only. Every commit on `main` is a published version (tag `vX.Y.Z`). | – | – |
| `develop` | Integration branch and GitHub default branch. All day-to-day work lands here. | `main` | `main` (through `release/*`) |
| `feature/<name>` | New features. | `develop` | `develop` |
| `fix/<name>` | Bug fixes that can wait for the next release. | `develop` | `develop` |
| `docs/<name>`, `refactor/<name>`, `chore/<name>` | Documentation, refactors, tooling. | `develop` | `develop` |
| `release/X.Y.Z` | Version bump, CHANGELOG date, last fixes. | `develop` | `main`, then back into `develop` |
| `hotfix/X.Y.Z` | Urgent fix for the released version. | `main` | `main`, then back into `develop` |

## Day-to-day

```powershell
git switch develop; git pull
git switch -c feature/my-change
# ...work, commit...
git push -u origin feature/my-change
gh pr create --base develop
```

Merge with **squash**. The branch is deleted automatically after the merge (repository setting
"Automatically delete head branches"); delete your local copy with `git branch -D feature/my-change`.

## Releasing

1. `git switch -c release/X.Y.Z origin/develop`, bump the version (`ecoa/__init__.py`,
   `packaging/ecoa.iss`) and turn `Unreleased` in `CHANGELOG.md` into `X.Y.Z - <date>`.
2. PR `release/X.Y.Z` → `main`, run the tests, merge.
3. Tag `main`: `git tag vX.Y.Z origin/main; git push origin vX.Y.Z`. The Release workflow builds the
   installer and publishes the private release.
4. Publish the installer to the public `Vinizeira/ecoa-releases` repository (the in-app updater reads it):
   automatically when the `ECOA_RELEASES_TOKEN` secret exists, otherwise with
   `packaging/publish_public_release.ps1`.
5. Merge `main` back into `develop` (PR `main` → `develop`) so both carry the version bump.

Hotfixes follow the same steps, starting from `main` as `hotfix/X.Y.Z`.

# `.github` — Centralized Configuration for `ahmedthebest31`

This repository hosts reusable GitHub Actions workflows and the account-wide community health files that apply to every repository on the `ahmedthebest31` account.

## Contents

- `.github/workflows/validate-fastlane.yml` — reusable workflow (`workflow_call`) that validates Fastlane supply metadata and IzzyOnDroid-specific constraints for Android apps.
- `.github/workflows/badge-alt-text.yml` — reusable workflow (`workflow_call`) that rewrites each README badge's alt text so it carries the value the badge shows, so a screen reader announces it.
- `scripts/update_badge_alt_text.py` — the script that workflow runs: it reads each badge's JSON endpoint and keeps the alt text in sync.
- `.github/FUNDING.yml` — account-wide sponsorship links (PayPal + InstaPay). Any repository without its own funding file shows these on its Sponsor button.
- `.github/SECURITY.md` — how to report a vulnerability privately instead of in a public issue.
- `.github/CODE_OF_CONDUCT.md` — the Contributor Covenant that applies to issues, pull requests and discussions.
- `.github/PULL_REQUEST_TEMPLATE.md` — the pull request checklist used by repositories that do not define their own.

## Usage

Reference the reusable workflow from any Android repository:

```yaml
jobs:
  validate:
    uses: ahmedthebest31/.github/.github/workflows/validate-fastlane.yml@main
```

Pass an optional `fastlane_dir` input to override the default `fastlane/metadata/android` path.

### Badge alt text

A screen reader announces a badge image's alt text, not the number drawn inside the image. `![Downloads](…)` is read as "Downloads", and the count is lost. `badge-alt-text.yml` reads each shields.io badge's own JSON endpoint and rewrites the alt text to `<label>: <value>`, so that badge becomes "downloads: 63k". A badge whose value cannot be read is left alone, a README with no badge is left alone, and nothing is committed unless a value changed.

Add this file to a repository that has badges. It runs every Monday and on demand:

```yaml
name: Badge alt text
on:
  schedule:
    - cron: "23 4 * * 1"
  workflow_dispatch:
permissions:
  contents: write
jobs:
  badge-alt-text:
    uses: ahmedthebest31/.github/.github/workflows/badge-alt-text.yml@main
```

Pass an optional `readme` input to point the workflow at a README with another name, or `commit_message` to change the commit message.

A branch protected with required status checks refuses the direct push, and a commit cannot satisfy those checks before it is on the branch. The workflow then puts the commit on a `badge-alt-text` branch, opens a pull request, and merges it (rebased, so the commit keeps its author) once that pull request's checks pass. GitHub holds the checks of a pull request opened by a workflow until someone approves them, so the workflow approves its own run. That needs the repository to allow GitHub Actions to create pull requests (Settings, Actions, General), and the workflow that reports the checks named with the `check_workflow` input:

```yaml
jobs:
  badge-alt-text:
    uses: ahmedthebest31/.github/.github/workflows/badge-alt-text.yml@main
    with:
      check_workflow: build_addon.yml
```

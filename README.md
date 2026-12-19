# `.github` — Centralized Configuration for `ahmedthebest31`

This repository hosts reusable GitHub Actions workflows and the account-wide community health files that apply to every repository on the `ahmedthebest31` account.

## Contents

- `.github/workflows/validate-fastlane.yml` — reusable workflow (`workflow_call`) that validates Fastlane supply metadata and IzzyOnDroid-specific constraints for Android apps.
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

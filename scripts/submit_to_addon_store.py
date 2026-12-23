#!/usr/bin/env python3
"""Submit one add-on release to the NVDA Add-on Store.

The store takes a submission as a GitHub issue created from its "Add-on
registration" form in nvaccess/addon-datastore. That form's frontmatter attaches
the label autoSubmissionFromIssue, and the store's own pipeline runs on that
label, so an issue created through the API with the form's name goes through
exactly the same checks as one filled in by hand: automated validation of the
add-on file, a VirusTotal scan, and an automatic merge when they pass.

This script opens that issue, after proving the release really carries the
add-on file and that no earlier issue already covers this exact download URL.
Every check runs before the issue is created, and a failed check stops without
touching the store.

Two tokens come from the workflow:
  GITHUB_TOKEN  reads the calling repository's release. The workflow's own token.
  STORE_TOKEN   a classic token with the public_repo scope, used to open the issue.

Only the standard library is used, so nothing needs installing on the runner.
"""

import argparse
import configparser
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile

API = "https://api.github.com"
GRAPHQL = "https://api.github.com/graphql"
STORE_REPO = "nvaccess/addon-datastore"
FORM_NAME = "Add-on registration"
SUBMISSION_LABEL = "autoSubmissionFromIssue"
API_VERSIONS_URL = (
    "https://raw.githubusercontent.com/nvaccess/addon-datastore/master"
    "/transform/nvdaAPIVersions.json"
)
ADDON_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")
USER_AGENT = "nvda-addon-store-submit"


class Stop(Exception):
    """A check failed. Nothing was submitted."""


def request(url, token, method="GET", payload=None):
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": USER_AGENT,
    }
    if token:
        headers["Authorization"] = "Bearer " + token
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    call = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(call, timeout=120) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", "replace")[:400]
        raise Stop(f"{method} {url} returned {error.code}: {detail}")
    except urllib.error.URLError as error:
        raise Stop(f"{method} {url} failed: {error.reason}")


def graphql(token, query, variables):
    result = request(GRAPHQL, token, method="POST", payload={"query": query, "variables": variables})
    if result.get("errors"):
        messages = "; ".join(str(entry.get("message", "?")) for entry in result["errors"])
        raise Stop(f"GitHub rejected the submission issue: {messages}")
    return result.get("data") or {}


def tag_version(tag):
    return tag[1:] if tag[:1] in ("v", "V") else tag


def release_assets(repo, tag, token):
    """The release, retried briefly so a release whose assets are still uploading is not lost."""
    last = None
    for attempt in range(3):
        try:
            release = request(f"{API}/repos/{repo}/releases/tags/{tag}", token)
        except Stop as error:
            last = error
            time.sleep(20)
            continue
        if release.get("draft"):
            raise Stop(f"release {tag} is still a draft")
        if any(asset["name"].lower().endswith(".nvda-addon") for asset in release.get("assets", [])):
            return release
        last = Stop(f"release {tag} has no .nvda-addon asset yet")
        time.sleep(20)
    raise Stop(str(last))


def pick_asset(release, tag):
    """The one add-on file this version is published as."""
    version = tag_version(tag)
    addons = [asset for asset in release.get("assets", []) if asset["name"].lower().endswith(".nvda-addon")]
    if not addons:
        raise Stop(f"release {tag} has no .nvda-addon asset")
    preferred = [asset for asset in addons if asset["name"].lower().endswith(f"_v{version}.nvda-addon".lower())]
    if len(preferred) == 1:
        return preferred[0]
    if len(addons) == 1:
        return addons[0]
    names = ", ".join(asset["name"] for asset in addons)
    raise Stop(f"release {tag} carries several add-on files and none is named _v{version}: {names}")


def read_manifest(asset, token):
    """The add-on's manifest, read out of the published file itself.

    The store derives the add-on ID and version from this file, so taking them
    from the same place means the submission cannot describe a different
    add-on or version than the one the URL actually serves.
    """
    with tempfile.TemporaryDirectory() as work:
        path = os.path.join(work, asset["name"])
        call = urllib.request.Request(
            asset["url"],
            headers={
                "Authorization": "Bearer " + token,
                "Accept": "application/octet-stream",
                "User-Agent": USER_AGENT,
            },
        )
        try:
            with urllib.request.urlopen(call, timeout=300) as response, open(path, "wb") as out:
                while True:
                    chunk = response.read(1 << 20)
                    if not chunk:
                        break
                    out.write(chunk)
        except urllib.error.URLError as error:
            raise Stop(f"could not download {asset['name']}: {error}")
        try:
            with zipfile.ZipFile(path) as archive:
                names = [
                    name
                    for name in archive.namelist()
                    if os.path.basename(name) == "manifest.ini" and name.count("/") <= 1
                ]
                if not names:
                    raise Stop(f"{asset['name']} has no manifest.ini at its top level")
                raw = archive.read(sorted(names)[0]).decode("utf-8-sig")
        except zipfile.BadZipFile:
            raise Stop(f"{asset['name']} is not a zip archive")

    # NVDA add-on manifests have no INI section header; inject one so
    # configparser can read them. This is the same trick the build uses.
    parser = configparser.ConfigParser()
    parser.read_string("[DEFAULT]\n" + raw)
    section = parser["DEFAULT"]
    return {
        key: (section.get(key) or "").strip()
        for key in ("name", "version", "author", "minimumNVDAVersion", "lastTestedNVDAVersion")
    }


def version_parts(value):
    numbers = [int(part) for part in re.findall(r"\d+", value or "")][:3]
    while len(numbers) < 3:
        numbers.append(0)
    return tuple(numbers)


def check_channel(channel, last_tested):
    """Refuse a stable submission for an NVDA API version the store still calls experimental."""
    try:
        with urllib.request.urlopen(API_VERSIONS_URL, timeout=30) as response:
            versions = json.loads(response.read().decode("utf-8"))
    except Exception:
        return "the store's API version list could not be read, so the channel is left to the store's own check"
    wanted = version_parts(last_tested)
    for entry in versions:
        api = entry.get("apiVer") or {}
        parts = (api.get("major", 0), api.get("minor", 0), api.get("patch", 0))
        if parts == wanted and entry.get("experimental") and channel == "stable":
            raise Stop(
                f"lastTestedNVDAVersion {last_tested} is still experimental, "
                "so the store only accepts this version on the beta or dev channel"
            )
    return None


def find_existing_issue(download_url, token):
    """An earlier submission issue for this exact file, open or closed.

    The download URL names one release asset, so it identifies one version. A
    submission that is still pending has an open issue; one that was published
    has a closed issue linked to its merged pull request. Either way the
    version has been submitted, and a second issue would only add noise.
    """
    for page in (1, 2):
        issues = request(
            f"{API}/repos/{STORE_REPO}/issues"
            f"?labels={SUBMISSION_LABEL}&state=all&per_page=100&page={page}",
            token,
        )
        if not isinstance(issues, list):
            raise Stop("the store's submission issues could not be read")
        for issue in issues:
            if download_url in (issue.get("body") or ""):
                return issue
        if len(issues) < 100:
            break
    return None


def issue_body(values):
    """The body the registration form renders, heading for heading.

    The store's pipeline reads this body by splitting on these headings, so it
    has to match the form exactly: no extra heading, and every field present.
    """
    lines = []
    for heading, value in (
        ("Download URL", values["download_url"]),
        ("Source URL", values["source_url"]),
        ("Publisher", values["publisher"]),
        ("Channel", values["channel"]),
        ("License Name", values["license_name"]),
        ("License URL", values["license_url"]),
    ):
        lines.extend([f"### {heading}", "", value, ""])
    return "\n".join(lines).rstrip() + "\n"


def create_issue(token, title, body):
    store = request(f"{API}/repos/{STORE_REPO}", token)
    data = graphql(
        token,
        "mutation($input: CreateIssueInput!){createIssue(input:$input){issue{number url}}}",
        {
            "input": {
                "repositoryId": store["node_id"],
                "title": title,
                "body": body,
                "issueTemplate": FORM_NAME,
            }
        },
    )
    issue = (data.get("createIssue") or {}).get("issue")
    if not issue:
        raise Stop("GitHub created no issue")
    return issue


def summarise(lines):
    for line in lines:
        print(line)
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    with open(path, "a", encoding="utf-8") as summary:
        summary.write("## NVDA add-on store submission\n\n")
        for line in lines:
            summary.write(f"- {line}\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, help="Repository the release belongs to, owner/name.")
    parser.add_argument("--tag", required=True, help="Release tag to submit, for example v2.3.0.")
    parser.add_argument("--channel", default="stable", choices=("stable", "beta", "dev"))
    parser.add_argument("--publisher", default="", help="Defaults to the manifest's author.")
    parser.add_argument("--source-url", default="", help="Defaults to the repository URL.")
    parser.add_argument("--license-name", default="GPL v2")
    parser.add_argument("--license-url", default="https://www.gnu.org/licenses/gpl-2.0.html")
    parser.add_argument("--dry-run", action="store_true", help="Check everything, create nothing.")
    parser.add_argument("--force", action="store_true", help="Submit even when an issue already exists.")
    args = parser.parse_args()

    repo_token = os.environ.get("GITHUB_TOKEN", "")
    store_token = os.environ.get("STORE_TOKEN", "")

    try:
        if not repo_token:
            raise Stop("GITHUB_TOKEN is not set")
        if not store_token and not args.dry_run:
            raise Stop("STORE_TOKEN is not set")

        release = release_assets(args.repo, args.tag, repo_token)
        asset = pick_asset(release, args.tag)
        manifest = read_manifest(asset, repo_token)

        addon_id = manifest["name"]
        version = manifest["version"]
        if not addon_id or not ADDON_ID_PATTERN.match(addon_id):
            raise Stop(f"the manifest's name {addon_id!r} is not a valid add-on ID")
        if version != tag_version(args.tag):
            raise Stop(
                f"release {args.tag} carries add-on version {version!r}; "
                "the tag and the manifest have to agree before this can be submitted"
            )

        note = check_channel(args.channel, manifest["lastTestedNVDAVersion"])
        publisher = args.publisher or manifest["author"] or args.repo.split("/")[0]
        source_url = args.source_url or f"https://github.com/{args.repo}"
        download_url = asset["browser_download_url"]

        values = {
            "download_url": download_url,
            "source_url": source_url,
            "publisher": publisher,
            "channel": args.channel,
            "license_name": args.license_name,
            "license_url": args.license_url,
        }
        title = f"[Submit add-on]: {addon_id} {version}"

        existing = find_existing_issue(download_url, store_token) if store_token else None
        if existing and not args.force:
            summarise(
                [
                    f"{addon_id} {version} already has a submission issue, so nothing was submitted.",
                    f"Existing issue: #{existing['number']} ({existing['state']}): {existing['html_url']}",
                    "Re-run with force to submit this version again.",
                ]
            )
            return 0

        if args.dry_run:
            summarise(
                [
                    f"Dry run for {args.repo} {args.tag}: nothing was submitted.",
                    f"Add-on: {addon_id} {version} on the {args.channel} channel",
                    f"File: {asset['name']}",
                    f"Download URL: {download_url}",
                    f"Publisher: {publisher}",
                    f"Issue title: {title}",
                    note or f"Channel {args.channel} fits lastTestedNVDAVersion {manifest['lastTestedNVDAVersion']}.",
                    f"Would open: an issue on {STORE_REPO} labelled {SUBMISSION_LABEL}",
                ]
            )
            return 0

        issue = create_issue(store_token, title, issue_body(values))
        summarise(
            [
                f"Submitted {addon_id} {version} to the NVDA add-on store.",
                f"Issue: #{issue['number']}: {issue['url']}",
                f"File: {asset['name']}",
                "The store now validates the add-on and scans it with VirusTotal; "
                "the pull request merges itself when the checks pass.",
            ]
        )
        return 0

    except Stop as error:
        message = str(error)
        print(f"::warning::NVDA add-on store submission: {message}")
        summarise([f"Not submitted: {message}"])
        return 1


if __name__ == "__main__":
    sys.exit(main())

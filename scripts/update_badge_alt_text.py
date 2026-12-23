#!/usr/bin/env python3
"""Rewrite README badge alt text so it carries the value the badge shows.

A screen reader announces an image's alt text, not the pixels inside the
image. A shields.io badge draws "downloads | 63k" but a README that says
``![Downloads](https://img.shields.io/github/downloads/owner/repo/total)``
announces only "Downloads", so the number is lost.

For every badge image this script reads the badge's own JSON endpoint
(the same URL with ``.json`` on the end) and rewrites the alt text to
``<label>: <value>``, for example ``downloads: 63k``. The text is derived
from the endpoint alone, so a second run produces the same file and
changes nothing.

What it will not do:

* touch anything except the alt text of a badge image;
* guess a value for a badge it cannot read (a failed request, or a badge
  that only reports an error such as "invalid" or "no status") - that
  badge is left exactly as it was;
* add a badge, remove a badge, or change a badge URL;
* write the file when nothing changed.

Exit status is 0 whether or not anything changed; with ``--check`` it is
1 when a change is pending, for tests.
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

SHIELDS_HOST = "img.shields.io"
USER_AGENT = "badge-alt-text/1.0 (+https://github.com/ahmedthebest31/.github)"
TIMEOUT_SECONDS = 20

README_NAMES = (
    "README.md",
    "readme.md",
    "Readme.md",
    "README.markdown",
    "README.MD",
    "ReadMe.md",
)

# A GitHub Actions status badge is not a shields.io URL, but shields exposes
# the same workflow status, so its value is still readable.
GITHUB_ACTIONS_BADGE = re.compile(
    r"^https?://github\.com/([^/]+)/([^/]+)/actions/workflows/([^/?#]+)/badge\.svg"
    r"(\?[^#]*)?$"
)

# Messages a badge returns when it has no real value to show. Leaving those
# alt texts alone is better than writing "invalid" into a README.
NOT_A_VALUE = frozenset(
    {
        "invalid",
        "no status",
        "not found",
        "repo or release not found",
        "inaccessible",
        "unknown",
        "error",
        "not enough data",
        "no releases",
        "no releases or downloads",
        "badge not found",
        "404",
        "not available",
        "unable to select next milestone",
        "no milestone",
        "invalid response data",
    }
)

_html_escape = {"&": "&amp;", '"': "&quot;", "<": "&lt;", ">": "&gt;"}

_cache: dict[str, str | None] = {}
_stats = {"badges": 0, "read": 0, "skipped": 0}


def shields_json_url(url: str) -> str | None:
    """Return the JSON endpoint for a badge URL, or None if it is not a badge."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https"):
        return None
    host = parts.netloc.lower()
    if host in (SHIELDS_HOST, "shields.io"):
        path = parts.path
        if path.endswith(".svg"):
            path = path[: -len(".svg")]
        if not path or path == "/":
            return None
        return urllib.parse.urlunsplit(
            ("https", SHIELDS_HOST, path + ".json", parts.query, "")
        )
    match = GITHUB_ACTIONS_BADGE.match(url)
    if match:
        owner, repo, workflow = match.group(1), match.group(2), match.group(3)
        query = (match.group(4) or "").lstrip("?")
        path = f"/github/actions/workflow/status/{owner}/{repo}/{workflow}.json"
        return urllib.parse.urlunsplit(("https", SHIELDS_HOST, path, query, ""))
    return None


def fetch_badge(url: str) -> dict | None:
    """Fetch one badge's JSON description, or None when it cannot be read."""
    request = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            return json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print(f"  could not read {url}: {exc}", file=sys.stderr)
        return None


def clean_alt(text: str) -> str:
    """Make a value safe to sit inside markdown alt text or an HTML attribute."""
    return " ".join(str(text).split()).replace("[", "(").replace("]", ")")


def alt_for(url: str) -> str | None:
    """Return the alt text a badge should carry, or None when it is not known."""
    json_url = shields_json_url(url)
    if json_url is None:
        return None
    if json_url in _cache:
        return _cache[json_url]

    _stats["badges"] += 1
    value = None
    data = fetch_badge(json_url)
    if data is not None:
        label = str(data.get("label") or "").strip()
        message = str(data.get("message") or "").strip()
        label_is_error = label.lower() in NOT_A_VALUE
        message_is_error = message.lower() in NOT_A_VALUE
        if message and not message_is_error and not label_is_error:
            value = clean_alt(f"{label}: {message}" if label else message)
            _stats["read"] += 1
        else:
            print(f"  no readable value for {url} ({label!r} / {message!r})", file=sys.stderr)
            _stats["skipped"] += 1
    else:
        _stats["skipped"] += 1

    _cache[json_url] = value
    return value


def rewrite_markdown(text: str) -> str:
    """Rewrite the alt text of every badge image written as ![](url)."""
    edits: list[tuple[int, int, str]] = []
    position = 0
    while True:
        start = text.find("![", position)
        if start < 0:
            break
        alt_end = text.find("]", start + 2)
        if alt_end < 0:
            break
        if alt_end + 1 >= len(text) or text[alt_end + 1] != "(":
            position = alt_end + 1
            continue

        # Walk to the matching close paren so a URL that contains ( or ) survives.
        depth = 0
        cursor = alt_end + 1
        while cursor < len(text):
            char = text[cursor]
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth == 0:
                    break
            cursor += 1
        if cursor >= len(text):
            break

        alt = text[start + 2 : alt_end]
        inside = text[alt_end + 2 : cursor].strip()
        url = inside.split()[0] if inside.split() else ""
        if url.startswith("<") and url.endswith(">"):
            url = url[1:-1]

        new_alt = alt_for(url)
        if new_alt is not None and clean_alt(alt) != new_alt:
            edits.append((start + 2, alt_end, new_alt))
        position = cursor + 1

    for begin, end, new_alt in reversed(edits):
        text = text[:begin] + new_alt + text[end:]
    return text


IMG_TAG = re.compile(r"<img\b[^>]*>", re.IGNORECASE)
SRC_ATTR = re.compile(r'src\s*=\s*"([^"]*)"', re.IGNORECASE)
ALT_ATTR = re.compile(r'alt\s*=\s*"([^"]*)"', re.IGNORECASE)
TAG_END = re.compile(r"\s*/?>$")


def escape_attribute(value: str) -> str:
    return "".join(_html_escape.get(char, char) for char in value)


def rewrite_html(text: str) -> str:
    """Rewrite the alt attribute of every badge image written as <img>."""
    pieces: list[str] = []
    last = 0
    for match in IMG_TAG.finditer(text):
        tag = match.group(0)
        src = SRC_ATTR.search(tag)
        if src is None:
            continue
        new_alt = alt_for(src.group(1).strip())
        if new_alt is None:
            continue

        alt = ALT_ATTR.search(tag)
        if alt is not None:
            if clean_alt(alt.group(1)) == new_alt:
                continue
            new_tag = tag[: alt.start(1)] + escape_attribute(new_alt) + tag[alt.end(1) :]
        else:
            new_tag = TAG_END.sub(
                lambda end: f' alt="{escape_attribute(new_alt)}"{end.group(0)}', tag, count=1
            )
        pieces.append(text[last : match.start()])
        pieces.append(new_tag)
        last = match.end()

    if not pieces:
        return text
    pieces.append(text[last:])
    return "".join(pieces)


def detect_readmes() -> list[str]:
    import os

    return [name for name in README_NAMES if os.path.isfile(name)]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Carry each README badge's value in its alt text."
    )
    parser.add_argument(
        "paths",
        nargs="*",
        help="README files to update; the usual names are found automatically when empty",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="show what would change without writing it; exit 1 if anything would",
    )
    args = parser.parse_args(argv)

    paths = args.paths or detect_readmes()
    if not paths:
        print("No README found here, so there is no badge to describe.")
        return 0

    pending = 0
    for path in paths:
        with open(path, encoding="utf-8") as handle:
            before = handle.read()

        after = rewrite_html(rewrite_markdown(before))
        if after == before:
            print(f"{path}: badge alt text already carries the values.")
            continue

        pending += 1
        if args.check:
            print(f"{path}: would change")
            for line in difflib.unified_diff(
                before.splitlines(), after.splitlines(), "before", "after", lineterm="", n=1
            ):
                print(f"  {line}")
            continue

        with open(path, "w", encoding="utf-8") as handle:
            handle.write(after)
        print(f"{path}: badge alt text updated.")

    print(
        f"badges read: {_stats['read']}, skipped: {_stats['skipped']}, "
        f"files changed: {pending}"
    )
    return 1 if (args.check and pending) else 0


if __name__ == "__main__":
    sys.exit(main())

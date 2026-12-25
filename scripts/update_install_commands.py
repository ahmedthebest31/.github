#!/usr/bin/env python3
"""Keep a README's install commands in step with what is actually released.

A README that says "winget install AhmedSamy.PureLink" is only true while the
package is in the winget repository, and a project whose Homebrew formula exists
but whose README never mentions Homebrew is telling half its story. Both facts
live outside the README, so they go stale without anyone touching the file.

For the repository this script runs in it reads the outside world, then edits the
README to match:

* Which package managers publish this project right now? The Homebrew tap and the
  winget repository are read for real, and a package counts only when the
  manifest that installs it points back at this repository. A package that is
  submitted but not accepted yet is therefore invisible, which is the point.
* Does the README say the same thing? Every install command in the README is
  parsed. A published route that is not documented is added to the README's
  install section, and a version written into a command is corrected to the
  latest release.

What it will not do:

* touch a line that is not part of an install command or the block that carries
  one;
* remove a command, or judge a route it cannot read - those are reported and
  left alone, because a command can still be right while the check is wrong;
* invent an install section in a README that has none;
* put a POSIX command inside a PowerShell block, or a macOS command under a
  Windows heading;
* write the file when nothing changed.

Exit status is 0 whether or not anything changed; with ``--check`` it is 1 when
a change is pending, for tests.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

API = "https://api.github.com"
RAW = "https://raw.githubusercontent.com"
TOKEN = os.environ.get("GITHUB_TOKEN", "")
TIMEOUT_SECONDS = 30

README_NAMES = ("README.md", "readme.md", "Readme.md", "README.markdown", "ReadMe.md")

# Shells a POSIX command can live in. A PowerShell or cmd block is not one.
POSIX_FENCES = frozenset({"", "sh", "bash", "shell", "console", "zsh", "terminal", "sh-session", "shell-session", "text"})
POWERSHELL_FENCES = frozenset({"powershell", "pwsh", "ps1", "ps", "bat", "cmd"})

INSTALL_HEADING = re.compile(
    r"(?i)^#{1,6}\s*(?:\S+\s+)?(install|installation|download|get started|getting started|setup|quick ?start)\b"
)
HEADING = re.compile(r"^(?P<hashes>#{1,6})\s+(?P<text>.*)$")
RULE = re.compile(r"^\s*(?:---+|\*\*\*+|___+)\s*$")

# A command is recognised by the manager that owns it. The pattern captures the
# package; the manager decides which fence and which heading it belongs in.
COMMANDS = (
    ("brew-cask", re.compile(r"^brew install --cask (?:[^\s/]+/tap/)?(?P<pkg>[A-Za-z0-9][\w.+-]*)(?P<rest>.*)$")),
    ("brew-formula", re.compile(r"^brew install (?:--formula )?(?:[^\s/]+/tap/)?(?P<pkg>[A-Za-z0-9][\w.+-]*)(?P<rest>.*)$")),
    ("winget", re.compile(r"^winget install (?:--id |-e --id )?(?P<pkg>[A-Za-z0-9][\w.+-]*)(?P<rest>.*)$")),
    ("scoop", re.compile(r"^scoop install (?P<pkg>[A-Za-z0-9][\w.+-]*)(?P<rest>.*)$")),
    ("choco", re.compile(r"^choco install (?P<pkg>[A-Za-z0-9][\w.+-]*)(?P<rest>.*)$")),
    ("cargo", re.compile(r"^cargo install (?P<pkg>[A-Za-z0-9][\w.+-]*)(?P<rest>.*)$")),
    ("go", re.compile(r"^go install (?P<pkg>[A-Za-z0-9][\w./@-]*)(?P<rest>.*)$")),
    ("npm", re.compile(r"^npm (?:install|i) (?:-g|--global) (?P<pkg>[A-Za-z0-9@][\w@/.-]*)(?P<rest>.*)$")),
    ("pip", re.compile(r"^(?:pip|pip3|uv pip) install (?P<pkg>[A-Za-z0-9][\w.+-]*)(?P<rest>.*)$")),
    ("dotnet", re.compile(r"^dotnet tool install (?:--global )?(?P<pkg>[A-Za-z0-9][\w.+-]*)(?P<rest>.*)$")),
)

VERSION_FLAG = re.compile(r"(?P<lead>\s--version[ =])(?P<version>\d[^\s]*)")
GO_VERSION = re.compile(r"@v(?P<version>\d[^\s]*)")
COMMENT_TAIL = re.compile(r"\s+#.*$")

# What each manager needs around its command, and which platform words belong
# to somebody else: a Homebrew line must not land under "Windows".
MANAGERS = {
    "brew-formula": {
        "heading": "Homebrew",
        "fence": "sh",
        "platform": {"macos", "mac", "homebrew", "linux", "unix", "darwin"},
        "foreign": {"windows", "winget", "powershell", "cmd", "scoop", "chocolatey", "msi", "exe"},
    },
    "brew-cask": {
        "heading": "Homebrew",
        "fence": "sh",
        "platform": {"macos", "mac", "homebrew", "darwin", "app"},
        "foreign": {"windows", "winget", "powershell", "cmd", "scoop", "chocolatey", "msi", "exe"},
    },
    "winget": {
        "heading": "Windows Package Manager",
        "fence": "powershell",
        "platform": {"windows", "winget", "powershell", "package manager", "cmd"},
        "foreign": {"macos", "mac", "homebrew", "darwin", "linux"},
    },
    "scoop": {
        "heading": "Scoop",
        "fence": "powershell",
        "platform": {"windows", "scoop", "powershell"},
        "foreign": {"macos", "mac", "homebrew", "darwin", "linux"},
    },
}


class Unverifiable(Exception):
    """A manifest could not be read, so its route cannot be judged either way."""


def fail(message: str) -> "NoReturn":
    print(f"error: {message}", file=sys.stderr)
    raise SystemExit(1)


def api(path: str) -> object:
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "install-commands/1.0"}
    if TOKEN:
        headers["Authorization"] = f"Bearer {TOKEN}"
    request = urllib.request.Request(API + path, headers=headers)
    last = "no attempt made"
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return None
            last = f"HTTP {error.code}"
        except (urllib.error.URLError, TimeoutError) as error:
            last = str(error)
        if attempt < 2:
            time.sleep(2 * (attempt + 1))
    raise Unverifiable(f"{path}: {last}")


def raw(repo: str, path: str) -> str | None:
    """A file's text, None when it is not there, and an error when it is
    unreachable: a package that cannot be read is not a package that is absent."""
    request = urllib.request.Request(
        f"{RAW}/{repo}/HEAD/{path}", headers={"User-Agent": "install-commands/1.0"}
    )
    last = "no attempt made"
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
                return response.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return None
            last = f"HTTP {error.code}"
        except (urllib.error.URLError, TimeoutError) as error:
            last = str(error)
        if attempt < 2:
            time.sleep(2 * (attempt + 1))
    raise Unverifiable(f"{repo}/{path}: {last}")


def list_dir(repo: str, path: str) -> list[dict]:
    """Entries of a directory, or an empty list when it is not there."""
    try:
        result = api(f"/repos/{repo}/contents/{path}")
    except Unverifiable as error:
        raise error
    if not isinstance(result, list):
        return []
    return result


def latest_release(repo: str) -> dict | None:
    release = api(f"/repos/{repo}/releases/latest")
    if not isinstance(release, dict) or release.get("draft") or release.get("prerelease"):
        return None
    return release


def version_key(text: str) -> tuple:
    """Sort versions the way a person would, so 4.10.0 comes after 4.9.0."""
    return tuple(int(part) if part.isdigit() else 0 for part in re.split(r"[.\-+]", text))


def homebrew_routes(repo: str, tap: str, problems: list[str]) -> list[dict]:
    """Formulae and casks in the tap whose download points at this repository."""
    routes = []
    owner = tap.split("/")[0]
    for manager, directory in (("brew-formula", "Formula"), ("brew-cask", "Casks")):
        try:
            entries = list_dir(tap, directory)
        except Unverifiable as error:
            problems.append(f"could not list {directory} in the tap ({error})")
            continue
        for entry in entries:
            name = entry.get("name", "")
            if not name.endswith(".rb"):
                continue
            try:
                text = raw(tap, f"{directory}/{name}")
            except Unverifiable as error:
                problems.append(f"could not read {error}")
                continue
            if not text:
                continue
            if not re.search(rf"(?i)github\.com/{re.escape(repo)}/", text):
                continue
            package = name[:-3]
            if manager == "brew-cask":
                command = f"brew install --cask {owner}/tap/{package}"
            else:
                command = f"brew install {owner}/tap/{package}"
            routes.append(
                {
                    "manager": manager,
                    "package": package,
                    "command": command,
                    "source": f"{tap}/{directory}/{name}",
                    "version": None,
                }
            )
    return routes


def winget_routes(repo: str, publisher: str, problems: list[str]) -> list[dict]:
    """winget packages whose installer is a download from this repository."""
    routes = []
    base = f"manifests/{publisher[0].lower()}/{publisher}"
    try:
        packages = list_dir("microsoft/winget-pkgs", base)
    except Unverifiable as error:
        problems.append(f"could not list the winget publisher folder ({error})")
        return routes
    for entry in packages:
        if entry.get("type") != "dir":
            continue
        package = entry["name"]
        identifier = f"{publisher}.{package}"
        try:
            versions = [
                item["name"]
                for item in list_dir("microsoft/winget-pkgs", f"{base}/{package}")
                if item.get("type") == "dir"
            ]
        except Unverifiable as error:
            problems.append(f"could not list the versions of {identifier} ({error})")
            continue
        if not versions:
            continue
        newest = max(versions, key=version_key)
        try:
            manifest = raw("microsoft/winget-pkgs", f"{base}/{package}/{newest}/{identifier}.installer.yaml")
        except Unverifiable as error:
            problems.append(f"could not read the {identifier} manifest ({error})")
            continue
        if not manifest:
            continue
        if not re.search(rf"(?i)github\.com/{re.escape(repo)}/", manifest):
            continue
        routes.append(
            {
                "manager": "winget",
                "package": identifier,
                "command": f"winget install {identifier}",
                "source": f"microsoft/winget-pkgs/{base}/{package}/{newest}",
                "version": newest,
            }
        )
    return routes


class Line:
    """One README line, with the fence and the heading it sits under."""

    def __init__(self, number: int, text: str) -> None:
        self.number = number
        self.text = text
        self.in_fence = False
        self.is_marker = False
        self.fence_lang = ""
        self.heading = ""  # nearest heading above, lower-cased
        self.heading_level = 0
        self.command: tuple[str, str, str] | None = None  # (manager, package, command)


def read_lines(text: str) -> list[Line]:
    lines = []
    lang = ""
    heading = ""
    level = 0
    for number, raw_line in enumerate(text.splitlines(keepends=True), start=1):
        line = Line(number, raw_line)
        body = raw_line.rstrip("\n")
        fence = re.match(r"^\s*(?P<fence>```+|~~~+)\s*(?P<lang>[\w+#.-]*)\s*$", body)
        if fence:
            line.is_marker = True
            lang = "" if lang else fence.group("lang").lower()
            line.in_fence = False
            line.fence_lang = lang
            line.heading, line.heading_level = heading, level
            lines.append(line)
            continue
        if not lang:
            found = HEADING.match(body)
            if found:
                heading = found.group("text").strip().lower()
                level = len(found.group("hashes"))
        line.in_fence = bool(lang)
        line.fence_lang = lang
        line.heading, line.heading_level = heading, level
        if line.in_fence:
            command = re.sub(r"^\s*(?:\$ )?", "", body).strip()
            for manager, pattern in COMMANDS:
                found = pattern.match(command)
                if found:
                    line.command = (manager, found.group("pkg"), command)
                    break
        lines.append(line)
    return lines


def documented(lines: list[Line], route: dict) -> bool:
    """Whether the README already names this route's package for its manager.

    A bare "brew install cliptype" counts for the cask as much as the fully
    qualified name does: the package is what identifies the route.
    """
    for line in lines:
        if not line.command:
            continue
        manager, package, _text = line.command
        if manager == route["manager"] and package.lower() == route["package"].lower():
            return True
    return False


def section_bounds(lines: list[Line]) -> tuple[int, int, int] | None:
    """The install section: its first line, the line it ends before, its level."""
    start = None
    level = 0
    for line in lines:
        if line.in_fence:
            continue
        found = HEADING.match(line.text)
        if found and INSTALL_HEADING.match(line.text):
            start = line.number - 1
            level = len(found.group("hashes"))
            continue
        if start is None:
            continue
        if found and len(found.group("hashes")) <= level:
            return start, line.number - 1, level
        if RULE.match(line.text):
            return start, line.number - 1, level
    if start is None:
        return None
    return start, len(lines), level


def compatible_heading(manager: str, heading: str) -> bool:
    """A route goes under a heading about its own platform, or a neutral one."""
    spec = MANAGERS[manager]
    words = set(re.findall(r"[a-z]+", heading))
    if words & spec["foreign"]:
        return False
    return True


PACKAGE_MANAGERS = frozenset({"brew-formula", "brew-cask", "winget", "scoop", "choco"})


def fences_in(lines: list[Line], bounds: tuple[int, int, int]) -> list[dict]:
    """Every code fence in the install section, with what it carries."""
    start, end, _level = bounds
    fences: list[dict] = []
    current = None
    for line in lines[start:end]:
        if line.is_marker:
            if current is None:
                current = {"start": line.number, "lang": line.fence_lang, "heading": line.heading, "commands": []}
            else:
                current["end"] = line.number
                fences.append(current)
                current = None
            continue
        if current is not None and line.command:
            current["commands"].append(line)
    return fences


def fence_for(fences: list[dict], route: dict) -> dict | None:
    """The fence a missing command belongs in, if one is already the right home.

    Two things qualify: a fence that already carries a command for this same
    package (the routes belong together), or a package-manager fence under a
    heading that names no other platform. A "From source" block and a Windows
    block are both wrong for a Homebrew line, so neither qualifies.
    """
    spec = MANAGERS[route["manager"]]
    wants_posix = spec["fence"] in POSIX_FENCES
    for fence in fences:
        if wants_posix and fence["lang"] not in POSIX_FENCES:
            continue
        if not wants_posix and fence["lang"] not in POWERSHELL_FENCES:
            continue
        if not compatible_heading(route["manager"], fence["heading"]):
            continue
        sibling = any(
            command[1].lower() == route["package"].lower() for command in fence["commands"]
        )
        if sibling:
            return fence
        neutral = not (set(re.findall(r"[a-z]+", fence["heading"])) & (spec["platform"] | spec["foreign"]))
        carries_manager = any(command[0] in PACKAGE_MANAGERS for command in fence["commands"])
        if neutral and carries_manager:
            return fence
    return None


def add_to_fence(lines: list[Line], fence: dict, command: str) -> None:
    anchor = lines[fence["commands"][0].number - 1]
    indent = re.match(r"^\s*", anchor.text).group(0)
    anchor.text = f"{indent}{command}\n" + anchor.text


def add_block(lines: list[Line], bounds: tuple[int, int, int], route: dict) -> None:
    """Append a small block for a manager the install section does not cover."""
    spec = MANAGERS[route["manager"]]
    start, end, level = bounds
    body = lines[start:end]
    last = len(body) - 1
    while last >= 0 and not body[last].text.strip():
        last -= 1
    insert_at = start + last + 1
    heading_level = "#" * min(level + 1, 6)
    block = (
        f"\n{heading_level} {spec['heading']}\n\n"
        f"```{spec['fence']}\n{route['command']}\n```\n"
    )
    if insert_at < len(lines):
        lines[insert_at].text = block + lines[insert_at].text
    else:
        lines[-1].text = lines[-1].text.rstrip("\n") + "\n" + block


def fix_version(line: Line, latest: str, packages: set[str]) -> bool:
    """Correct a version written into a command for this project's package."""
    if not line.command:
        return False
    manager, package, text = line.command
    if package.lower() not in packages:
        return False
    fixed = text
    match = VERSION_FLAG.search(fixed)
    if match and match.group("version") != latest:
        fixed = VERSION_FLAG.sub(lambda m: m.group("lead") + latest, fixed, count=1)
    if manager == "go":
        match = GO_VERSION.search(fixed)
        if match and match.group("version") != latest:
            fixed = GO_VERSION.sub(lambda m: "@v" + latest, fixed, count=1)
    if fixed == text:
        return False
    line.text = line.text.replace(text, fixed, 1)
    line.command = (manager, package, fixed)
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, help="owner/name of the repository the README belongs to")
    parser.add_argument("--readme", default="", help="README path; empty finds the usual names")
    parser.add_argument("--tap", default="ahmedthebest31/homebrew-tap", help="Homebrew tap that may carry this project")
    parser.add_argument("--winget-publisher", default="AhmedSamy", help="winget publisher folder to search")
    parser.add_argument("--summary", default="", help="write the run report to this file as well")
    parser.add_argument("--check", action="store_true", help="exit 1 when a change is pending")
    args = parser.parse_args()

    repo = args.repo
    root = Path.cwd()
    readme_path = Path(args.readme) if args.readme else next(
        (root / name for name in README_NAMES if (root / name).is_file()), None
    )
    if readme_path is None or not readme_path.is_file():
        fail("no README found, so there is nothing to keep in step")

    release = latest_release(repo)
    if release is None:
        print(f"{repo} has no published stable release, so there is no version to document.")
        return 0
    tag = release["tag_name"]
    latest = tag[1:] if tag.startswith("v") else tag
    print(f"{repo} latest release: {tag}")

    problems: list[str] = []
    routes = homebrew_routes(repo, args.tap, problems) + winget_routes(repo, args.winget_publisher, problems)

    before = readme_path.read_text()
    lines = read_lines(before)
    bounds = section_bounds(lines)

    report = [
        f"### {repo}",
        "",
        f"Latest release: `{tag}`",
        "",
        "| Route | Package | Published version | In the README |",
        "| --- | --- | --- | --- |",
    ]
    added: list[str] = []
    versioned: list[str] = []
    skipped: list[str] = []
    behind: list[str] = []

    if not routes:
        report.append("| none found | | | |")
    for route in routes:
        already = documented(lines, route)
        version = route["version"] or "n/a"
        report.append(f"| {route['manager']} | `{route['package']}` | {version} | {'yes' if already else 'no'} |")
        if route["version"] and version_key(route["version"]) < version_key(latest):
            behind.append(f"{route['manager']} `{route['package']}` is at {route['version']}, the release is {latest}")
        if already:
            continue
        if bounds is None:
            skipped.append(f"`{route['command']}` - the README has no install section to add it to")
            continue
        fence = fence_for(fences_in(lines, bounds), route)
        if fence is not None:
            add_to_fence(lines, fence, route["command"])
        else:
            add_block(lines, bounds, route)
        added.append(route["command"])

    packages = {route["package"].lower() for route in routes}
    for line in lines:
        if fix_version(line, latest, packages):
            versioned.append(line.command[2] if line.command else "")

    after = "".join(line.text for line in lines)
    changed = after != before

    if added:
        report += ["", "Added:", *[f"- `{command}`" for command in added]]
    if versioned:
        report += ["", "Version corrected:", *[f"- `{command}`" for command in versioned]]
    if behind:
        report += ["", "Published, but behind the release:", *[f"- {item}" for item in behind]]
    if skipped:
        report += ["", "Left alone:", *[f"- {item}" for item in skipped]]
    if problems:
        report += ["", "Could not be checked:", *[f"- {item}" for item in problems]]
    if not changed:
        report += ["", "Nothing to change: the README already says this."]

    summary = "\n".join(report) + "\n"
    print()
    print(summary)
    if args.summary:
        Path(args.summary).write_text(summary)

    if not changed:
        return 0
    if args.check:
        print("a change is pending")
        return 1
    readme_path.write_text(after)
    print(f"{readme_path.name} updated")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

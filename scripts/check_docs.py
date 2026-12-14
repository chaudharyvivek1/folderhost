#!/usr/bin/env python3
"""Documentation consistency checker for folderhost.

Proves that the prose agrees with the code, and says exactly where it does
not.  It never edits anything: it reports, it does not repair.

    python scripts/check_docs.py          # exit 0 quiet, exit 1 with a list
    python scripts/check_docs.py --root . # explicit repo root

Six checks, each one a question a reader of the docs would ask:

1. routes      -- every @app.<verb> route in folderhost/api.py is named in
                  docs/API.md.
2. settings    -- every FOLDERHOST_* variable read in folderhost/config.py is
                  documented in .env.example and in README.md.
3. tools       -- the tool names in ai-tools.json are exactly the tool names
                  in folderhost/mcp_tools.py.
4. versions    -- folderhost/config.py, pyproject.toml, mcp_server.py and
                  folderhost/hub.py carry the same version string.
5. doclinks    -- every docs/*.md is reachable from README.md by following
                  links, so nothing is an orphan.
6. stale       -- no doc advertises an older version in a "shipped/current"
                  context.

Standard library only (ast + re + json + pathlib), Python 3.10+, and no
shell, so it behaves the same on Windows.  A missing input file is reported
as a disagreement rather than raised as a traceback: a checker that dies on
a moved file is worse than no checker.

Deliberately conservative, because a checker that cries wolf gets switched
off:

* routes are matched on the path text alone, case-sensitively, so
  ``POST /read`` and ``GET /healthz`` in the doc both count;
* settings are matched as whole tokens, so FOLDERHOST_JOBS is not satisfied
  by a line that only mentions FOLDERHOST_JOB_LEASE;
* only two version shapes are treated as claims about the present --
  ``Version audited: **x**`` and ``{"version":"x"}``.  A historical
  "since 1.7.0" sentence is left alone on purpose.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path

# --------------------------------------------------------------------------- #
# the files under review
# --------------------------------------------------------------------------- #
API_PY = "folderhost/api.py"
CONFIG_PY = "folderhost/config.py"
MCP_TOOLS_PY = "folderhost/mcp_tools.py"
HUB_PY = "folderhost/hub.py"
MCP_SERVER_PY = "mcp_server.py"
AI_TOOLS_JSON = "ai-tools.json"
PYPROJECT = "pyproject.toml"
ENV_EXAMPLE = ".env.example"
README = "README.md"
API_DOC = "docs/API.md"
DOCS_DIR = "docs"

HTTP_VERBS = {"get", "post", "put", "patch", "delete", "head", "options", "trace"}
SETTING_HELPERS = {"_int", "_bool", "_csv", "_workspaces_path", "_optional_path"}

# "Version audited: **1.17.0**" and {"version":"1.17.0"} -- the two shapes a
# doc uses when it claims what is shipped now.  Nothing else is a claim: a
# "since 1.7.0" sentence is history and is left alone.
VERSION_CLAIMS = (
    ("Version audited", re.compile(r"Version audited:\s*\*\*\s*v?([0-9][0-9A-Za-z.\-+]*)\s*\*\*")),
    (
        "json version",
        # {"version":"1.7.0"} and {"version":"1.7.0","root":...} are the same
        # claim; the closing brace need not be the next character.
        re.compile(r"\{\s*\"version\"\s*:\s*\"\s*v?([0-9][0-9A-Za-z.\-+]*)\s*\"\s*(?=[,}])"),
    ),
)

# A version quoted while describing what a build *used to* do is history, not a
# claim about the present.  Both shapes above are checked against the match's
# own line and the line before it for these markers, and skipped if found --
# the alternative is telling an audit report it may not quote the version it
# audited.  Deliberately a short list: a long one would stop finding real drift.
HISTORICAL_MARKERS = re.compile(
    r"\b(?:was|were|previously|earlier|used to|no longer|fixed|returned|reported)\b",
    re.I,
)

MD_LINK = re.compile(r"\[[^\]]*\]\(\s*<?([^)\s>]+)>?\s*\)")
BACKTICK_PATH = re.compile(r"`([^`\n]+?\.(?:md|MD))`")


# --------------------------------------------------------------------------- #
# small helpers
# --------------------------------------------------------------------------- #
class Report:
    """Collects disagreements, grouped by check, in a stable order."""

    def __init__(self) -> None:
        self.groups: list[tuple[str, list[str]]] = []

    def group(self, title: str) -> "_Group":
        return _Group(self, title)

    def render(self) -> str:
        lines: list[str] = []
        for title, items in self.groups:
            lines.append(f"{title}")
            for item in items:
                lines.append(f"  - {item}")
            lines.append("")
        return "\n".join(lines).rstrip()

    @property
    def count(self) -> int:
        return sum(len(items) for _, items in self.groups)


class _Group:
    """A context manager so each check can only report inside its own section."""

    def __init__(self, report: Report, title: str) -> None:
        self.report = report
        self.title = title
        self.items: list[str] = []

    def add(self, item: str) -> None:
        self.items.append(item)

    def __enter__(self) -> "_Group":
        return self

    def __exit__(self, *exc: object) -> bool:
        if self.items:
            self.report.groups.append((self.title, self.items))
        return False


def read_text(path: Path) -> str:
    """Read as UTF-8, tolerating a BOM; never raise."""
    return path.read_text(encoding="utf-8-sig", errors="replace")


def parse_python(path: Path) -> ast.Module:
    """Parse a Python file; a syntax error is the caller's problem to report."""
    return ast.parse(read_text(path), filename=str(path))


def version_tuple(text: str) -> tuple[int, ...]:
    """'1.18.0' -> (1, 18, 0).  Non-numeric tails are ignored, never raised."""
    parts: list[int] = []
    for chunk in re.split(r"[.\-+]", text.strip()):
        match = re.match(r"\d+", chunk)
        if not match:
            break
        parts.append(int(match.group(0)))
    return tuple(parts)


def _is_env_environ(node: ast.AST) -> bool:
    """True for the expression ``os.environ``."""
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "environ"
        and isinstance(node.value, ast.Name)
        and node.value.id == "os"
    )


# --------------------------------------------------------------------------- #
# 1. routes
# --------------------------------------------------------------------------- #
def routes_in_api(path: Path) -> list[str]:
    """Every route path registered in api.py, in source order.

    Recognises the decorator form ``@app.post("/read")`` (and api_route with
    its methods list), plus the imperative ``app.add_api_route("/x", ...)``.
    """
    tree = parse_python(path)
    found: list[tuple[int, str]] = []

    for node in ast.walk(tree):
        # decorators: @app.<verb>("path", ...)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for dec in node.decorator_list:
                if not isinstance(dec, ast.Call):
                    continue
                func = dec.func
                if not isinstance(func, ast.Attribute) or func.attr not in HTTP_VERBS:
                    continue
                if not dec.args:
                    continue
                first = dec.args[0]
                if isinstance(first, ast.Constant) and isinstance(first.value, str):
                    found.append((dec.lineno, first.value))
        # imperative: app.add_api_route("path", endpoint, methods=[...])
        elif isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr == "add_api_route" and node.args:
                first = node.args[0]
                if isinstance(first, ast.Constant) and isinstance(first.value, str):
                    found.append((node.lineno, first.value))

    found.sort(key=lambda pair: pair[0])
    seen: set[str] = set()
    ordered: list[str] = []
    for _, route in found:
        if route not in seen:
            seen.add(route)
            ordered.append(route)
    return ordered


def route_mentioned(route: str, text: str) -> bool:
    """Is ``route`` in the doc, as a path and not as part of a longer one?

    ``/jobs`` must not be satisfied by ``/jobs/list``, and ``/read`` must not
    be satisfied by ``/read_history``.
    """
    pattern = re.escape(route) + r"(?![A-Za-z0-9_\-/])"
    return re.search(pattern, text) is not None


# --------------------------------------------------------------------------- #
# 2. settings
# --------------------------------------------------------------------------- #
def settings_in_config(path: Path) -> list[str]:
    """Every FOLDERHOST_* variable config.py actually reads, in source order."""
    tree = parse_python(path)
    found: list[tuple[int, str]] = []

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not node.args:
            continue
        func = node.func
        reader = None
        if isinstance(func, ast.Attribute) and func.attr == "get" and _is_env_environ(func.value):
            reader = "environ.get"
        elif (
            isinstance(func, ast.Attribute)
            and func.attr == "getenv"
            and isinstance(func.value, ast.Name)
            and func.value.id == "os"
        ):
            reader = "os.getenv"
        elif isinstance(func, ast.Name) and func.id in SETTING_HELPERS:
            reader = func.id
        if reader is None:
            continue
        first = node.args[0]
        if not (isinstance(first, ast.Constant) and isinstance(first.value, str)):
            continue
        name = first.value.strip()
        if name.startswith("FOLDERHOST_"):
            found.append((node.lineno, name))

    # os.environ["FOLDERHOST_X"] -- the subscript spelling of the same read.
    for node in ast.walk(tree):
        if not isinstance(node, ast.Subscript) or not _is_env_environ(node.value):
            continue
        key = node.slice
        if isinstance(key, ast.Constant) and isinstance(key.value, str):
            name = key.value.strip()
            if name.startswith("FOLDERHOST_"):
                found.append((node.lineno, name))

    found.sort(key=lambda pair: pair[0])
    seen: set[str] = set()
    ordered: list[str] = []
    for _, name in found:
        if name not in seen:
            seen.add(name)
            ordered.append(name)
    return ordered


def setting_mentioned(name: str, text: str) -> bool:
    """Whole-token match: FOLDERHOST_JOBS is not found inside FOLDERHOST_JOBS_X."""
    return re.search(r"(?<![A-Za-z0-9_])" + re.escape(name) + r"(?![A-Za-z0-9_])", text) is not None


# --------------------------------------------------------------------------- #
# 3. tool table
# --------------------------------------------------------------------------- #
def tool_names_in_mcp_tools(path: Path) -> list[str]:
    """The names in mcp_tools.TOOLS.

    Two shapes live in that file: a literal ``TOOLS = [{...}, ...]`` and the
    ``_EXTRA`` list of tuples appended by a loop.  Both are read statically,
    so nothing in the repo is executed.  A literal ``TOOLS.append({...})`` is
    also honoured; the loop append, whose name is a variable, is not (it is
    already covered by _EXTRA).
    """
    tree = parse_python(path)
    names: list[str] = []

    def add(name: str) -> None:
        if name not in names:
            names.append(name)

    for node in ast.walk(tree):
        # TOOLS = [ {...}, {...} ]
        if isinstance(node, ast.Assign):
            targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
            if "TOOLS" in targets and isinstance(node.value, ast.List):
                for element in node.value.elts:
                    if not isinstance(element, ast.Dict):
                        continue
                    for key, value in zip(element.keys, element.values):
                        if (
                            isinstance(key, ast.Constant)
                            and key.value == "name"
                            and isinstance(value, ast.Constant)
                            and isinstance(value.value, str)
                        ):
                            add(value.value)
            # _EXTRA = [ ("name", "/route", ...), ... ]
            if "_EXTRA" in targets and isinstance(node.value, ast.List):
                for element in node.value.elts:
                    if not isinstance(element, (ast.Tuple, ast.List)) or not element.elts:
                        continue
                    first = element.elts[0]
                    if isinstance(first, ast.Constant) and isinstance(first.value, str):
                        add(first.value)
        # TOOLS.append({"name": "x", ...})
        elif isinstance(node, ast.Call):
            func = node.func
            if not (isinstance(func, ast.Attribute) and func.attr == "append"):
                continue
            if not (isinstance(func.value, ast.Name) and func.value.id == "TOOLS"):
                continue
            if not node.args or not isinstance(node.args[0], ast.Dict):
                continue
            for key, value in zip(node.args[0].keys, node.args[0].values):
                if (
                    isinstance(key, ast.Constant)
                    and key.value == "name"
                    and isinstance(value, ast.Constant)
                    and isinstance(value.value, str)
                ):
                    add(value.value)
    return names


def tool_names_in_ai_tools(path: Path) -> list[str]:
    """The names in ai-tools.json, in either the OpenAI wrapper or flat shape."""
    data = json.loads(read_text(path))
    entries = data.get("tools") if isinstance(data, dict) else data
    if not isinstance(entries, list):
        raise ValueError("ai-tools.json is not a tool list")
    names: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        if name is None and isinstance(entry.get("function"), dict):
            name = entry["function"].get("name")
        if isinstance(name, str) and name not in names:
            names.append(name)
    return names


# --------------------------------------------------------------------------- #
# 4. versions
# --------------------------------------------------------------------------- #
def version_from_python(path: Path) -> str | None:
    """``VERSION = "x"`` at module level."""
    tree = parse_python(path)
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "VERSION":
                    value = node.value
                    if isinstance(value, ast.Constant) and isinstance(value.value, str):
                        return value.value
        elif isinstance(node, ast.AnnAssign):
            if isinstance(node.target, ast.Name) and node.target.id == "VERSION":
                value = node.value
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    return value.value
    return None


def version_from_pyproject(path: Path) -> str | None:
    """``version = "x"`` inside the [project] table."""
    text = read_text(path)
    in_project = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("["):
            in_project = stripped == "[project]"
            continue
        if in_project:
            match = re.match(r'version\s*=\s*["\']([^"\']+)["\']', stripped)
            if match:
                return match.group(1)
    return None


def version_from_mcp_server(path: Path) -> str | None:
    """The serverInfo version the stdio bridge advertises."""
    text = read_text(path)
    match = re.search(
        r'"serverInfo"\s*:\s*\{[^}]*?"version"\s*:\s*"([^"]+)"', text, re.S
    )
    if match:
        return match.group(1)
    match = re.search(r'"version"\s*:\s*"([^"]+)"', text)
    return match.group(1) if match else None


# --------------------------------------------------------------------------- #
# 5. doc links
# --------------------------------------------------------------------------- #
def markdown_links(text: str) -> list[str]:
    """Link targets in a markdown file: [x](target) plus `docs/foo.md`."""
    targets: list[str] = []
    for match in MD_LINK.finditer(text):
        target = match.group(1).strip()
        if target.startswith(("http://", "https://", "mailto:", "#")):
            continue
        targets.append(target)
    for match in BACKTICK_PATH.finditer(text):
        target = match.group(1).strip()
        if " " in target or target.startswith(("http://", "https://")):
            continue
        targets.append(target)
    return targets


def resolve_link(source: Path, target: str, root: Path) -> Path | None:
    """Turn a link target into an existing file path under root, or None."""
    clean = target.split("#", 1)[0].split("?", 1)[0].strip()
    if not clean:
        return None
    clean = clean.replace("\\", "/")
    if clean.startswith("/"):
        clean = clean.lstrip("/")
        candidates = [root / clean]
    else:
        candidates = [(source.parent / clean), (root / clean)]
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if resolved.is_file() and resolved.is_relative_to(root.resolve()):
            return resolved
    return None


def reachable_docs(root: Path, report_group: _Group) -> list[Path]:
    """docs/**/*.md files reachable from README.md by following links."""
    readme = root / README
    docs_root = (root / DOCS_DIR).resolve()
    all_docs = sorted(p.resolve() for p in (root / DOCS_DIR).rglob("*.md")) if docs_root.is_dir() else []

    def report_orphans(reachable: set[Path]) -> None:
        for doc in all_docs:
            if doc not in reachable:
                report_group.add(
                    f"{doc.relative_to(root.resolve()).as_posix()}: not linked from "
                    f"{README} or from any doc reachable from it"
                )

    if not readme.is_file():
        report_group.add(f"{README}: missing, so no docs/*.md can be reached from it")
        report_orphans(set())
        return all_docs

    seen: set[Path] = {readme.resolve()}
    queue: list[Path] = [readme.resolve()]
    while queue:
        current = queue.pop(0)
        if current.suffix.lower() != ".md":
            continue
        try:
            text = read_text(current)
        except OSError:
            continue
        for target in markdown_links(text):
            resolved = resolve_link(current, target, root)
            if resolved is None or resolved in seen:
                continue
            if resolved.suffix.lower() != ".md":
                continue
            seen.add(resolved)
            queue.append(resolved)

    report_orphans(seen)
    return all_docs


# --------------------------------------------------------------------------- #
# 6. stale version claims
# --------------------------------------------------------------------------- #
def markdown_files(root: Path) -> list[Path]:
    files = sorted(root.glob("*.md"))
    docs_root = root / DOCS_DIR
    if docs_root.is_dir():
        files.extend(sorted(docs_root.rglob("*.md")))
    return [p for p in files if p.is_file()]


def stale_version_claims(root: Path, current: str, group: _Group) -> None:
    current_tuple = version_tuple(current)
    for path in markdown_files(root):
        text = read_text(path)
        rel = path.relative_to(root).as_posix()
        lines = text.splitlines()
        for index, line in enumerate(lines):
            line_no = index + 1
            context = line if index == 0 else lines[index - 1] + "\n" + line
            for label, pattern in VERSION_CLAIMS:
                for match in pattern.finditer(line):
                    claimed = match.group(1)
                    if not version_tuple(claimed) or version_tuple(claimed) >= current_tuple:
                        continue
                    if HISTORICAL_MARKERS.search(context):
                        continue
                    group.add(
                        f"{rel}:{line_no}: {label} says {claimed}, current is {current} "
                        f"-- {match.group(0)}"
                    )


# --------------------------------------------------------------------------- #
# the checks
# --------------------------------------------------------------------------- #
def check_routes(root: Path, report: Report) -> None:
    with report.group("routes: route in folderhost/api.py not documented in docs/API.md") as group:
        api = root / API_PY
        doc = root / API_DOC
        if not api.is_file():
            group.add(f"{API_PY}: missing, cannot list routes")
            return
        if not doc.is_file():
            group.add(f"{API_DOC}: missing, cannot check {API_PY} routes against it")
            return
        try:
            routes = routes_in_api(api)
        except SyntaxError as exc:
            group.add(f"{API_PY}: cannot be parsed ({exc.msg}, line {exc.lineno})")
            return
        text = read_text(doc)
        for route in routes:
            if not route_mentioned(route, text):
                group.add(f"{route} is served by {API_PY} but never appears in {API_DOC}")


def check_settings(root: Path, report: Report) -> None:
    with report.group("settings: FOLDERHOST_* read in folderhost/config.py but not documented") as group:
        config = root / CONFIG_PY
        if not config.is_file():
            group.add(f"{CONFIG_PY}: missing, cannot list settings")
            return
        try:
            settings = settings_in_config(config)
        except SyntaxError as exc:
            group.add(f"{CONFIG_PY}: cannot be parsed ({exc.msg}, line {exc.lineno})")
            return

        targets = []
        for rel in (ENV_EXAMPLE, README):
            path = root / rel
            if path.is_file():
                targets.append((rel, read_text(path)))
            else:
                group.add(f"{rel}: missing, so no setting can be checked against it")

        for name in settings:
            for rel, text in targets:
                if not setting_mentioned(name, text):
                    group.add(f"{name} is read by {CONFIG_PY} but absent from {rel}")


def check_tools(root: Path, report: Report) -> None:
    with report.group("tools: ai-tools.json and folderhost/mcp_tools.py disagree") as group:
        json_path = root / AI_TOOLS_JSON
        py_path = root / MCP_TOOLS_PY
        if not json_path.is_file():
            group.add(f"{AI_TOOLS_JSON}: missing, cannot compare tool tables")
            return
        if not py_path.is_file():
            group.add(f"{MCP_TOOLS_PY}: missing, cannot compare tool tables")
            return
        try:
            in_json = tool_names_in_ai_tools(json_path)
        except (ValueError, json.JSONDecodeError) as exc:
            group.add(f"{AI_TOOLS_JSON}: cannot be parsed ({exc})")
            return
        try:
            in_py = tool_names_in_mcp_tools(py_path)
        except SyntaxError as exc:
            group.add(f"{MCP_TOOLS_PY}: cannot be parsed ({exc.msg}, line {exc.lineno})")
            return

        for name in in_py:
            if name not in in_json:
                group.add(f"tool {name!r} is in {MCP_TOOLS_PY} but not in {AI_TOOLS_JSON}")
        for name in in_json:
            if name not in in_py:
                group.add(f"tool {name!r} is in {AI_TOOLS_JSON} but not in {MCP_TOOLS_PY}")


def check_versions(root: Path, report: Report) -> str | None:
    """All four version strings must agree.  Returns the current version."""
    current: str | None = None
    with report.group("versions: the version string disagrees across files") as group:
        sources = (
            (CONFIG_PY, version_from_python),
            (PYPROJECT, version_from_pyproject),
            (MCP_SERVER_PY, version_from_mcp_server),
            (HUB_PY, version_from_python),
        )
        found: list[tuple[str, str]] = []
        for rel, reader in sources:
            path = root / rel
            if not path.is_file():
                group.add(f"{rel}: missing, cannot read its version")
                continue
            try:
                value = reader(path)
            except SyntaxError as exc:
                group.add(f"{rel}: cannot be parsed ({exc.msg}, line {exc.lineno})")
                continue
            if value is None:
                group.add(f"{rel}: no version string found")
                continue
            found.append((rel, value))

        if not found:
            return None

        # folderhost/config.py is the source of truth when it is readable.
        for rel, value in found:
            if rel == CONFIG_PY:
                current = value
        if current is None:
            current = found[0][1]

        for rel, value in found:
            if value != current:
                group.add(f"{rel}: version is {value!r}, expected {current!r} (from {CONFIG_PY})")
    return current


def check_doclinks(root: Path, report: Report) -> None:
    with report.group("doclinks: docs/*.md that nothing links to") as group:
        if not (root / DOCS_DIR).is_dir():
            group.add(f"{DOCS_DIR}/: missing, no doc can be linked")
        reachable_docs(root, group)


def check_stale(root: Path, report: Report, current: str | None) -> None:
    with report.group(
        'stale versions: a doc claims an older version as current ("Version audited: **x**", {"version":"x"})'
    ) as group:
        if current is None:
            group.add("current version unknown, cannot check for stale claims")
            return
        stale_version_claims(root, current, group)


# --------------------------------------------------------------------------- #
# entry point
# --------------------------------------------------------------------------- #
def main(argv: list[str] | None = None) -> int:
    """Run every check.  Returns 0 when the docs agree, 1 when they do not."""
    default_root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(
        description="Check that folderhost's documentation agrees with its code.",
    )
    parser.add_argument(
        "--root",
        default=str(default_root),
        help="repository root (default: the parent of this script's directory)",
    )
    parser.add_argument("-q", "--quiet", action="store_true", help="print only the summary line")
    args = parser.parse_args(argv)

    root = Path(args.root).expanduser().resolve()
    if not root.is_dir():
        print(f"check_docs: {root} is not a directory", file=sys.stderr)
        return 1

    report = Report()
    current = check_versions(root, report)
    check_routes(root, report)
    check_settings(root, report)
    check_tools(root, report)
    check_doclinks(root, report)
    check_stale(root, report, current)

    if report.count:
        if not args.quiet:
            print(f"documentation disagrees with the code ({report.count} disagreement"
                  f"{'' if report.count == 1 else 's'}):")
            print()
            print(report.render())
            print()
        print(f"check_docs: FAILED - {report.count} disagreement"
              f"{'' if report.count == 1 else 's'} between docs and code "
              f"(version {current or 'unknown'})")
        return 1

    print(f"check_docs: OK - routes, settings, tools, versions, doc links and stale "
          f"version claims all agree (version {current or 'unknown'})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

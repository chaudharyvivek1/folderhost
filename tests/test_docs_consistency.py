"""The documentation must agree with the code, and this test is the proof.

`scripts/check_docs.py` is the checker; this file runs it against the real
repository and fails the suite when it reports a disagreement, so documentation
drift is caught by CI on the same run as a broken test rather than six weeks
later by a reader.

The first test is the one that matters: if it is red, the docs and the code
disagree and the checker's output names every place.  It is not marked xfail --
the failure is real and somebody has to fix the docs.

The remaining tests keep the checker honest: a checker that always says OK
would pass the first test forever, so these build a tiny repository that is
wrong in one specific way each and assert the checker notices.
"""

from __future__ import annotations

import importlib.util
import sys
import textwrap
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CHECKER_PATH = REPO_ROOT / "scripts" / "check_docs.py"


def load_checker():
    """Import scripts/check_docs.py as a module without importing the package."""
    assert CHECKER_PATH.is_file(), f"{CHECKER_PATH} is missing"
    spec = importlib.util.spec_from_file_location("folderhost_check_docs", CHECKER_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def run_checker(root: Path, capsys) -> tuple[int, str]:
    module = load_checker()
    code = module.main(["--root", str(root)])
    captured = capsys.readouterr()
    return code, captured.out + captured.err


# --------------------------------------------------------------------------- #
# the real repository
# --------------------------------------------------------------------------- #
def test_documentation_agrees_with_code(capsys):
    """Every route, setting, tool, version and doc link agrees.  No excuses."""
    code, output = run_checker(REPO_ROOT, capsys)
    assert code == 0, (
        "scripts/check_docs.py found documentation that disagrees with the code.\n"
        "Fix the documentation (not the checker) and run it again:\n\n"
        f"{output}"
    )


# --------------------------------------------------------------------------- #
# the checker itself
# --------------------------------------------------------------------------- #
def build_repo(root: Path, *, consistent: bool) -> Path:
    """A miniature folderhost tree, correct unless ``consistent`` is False.

    When it is not consistent it is wrong in exactly one way per check, so a
    single assertion can name which check failed to notice.
    """
    (root / "folderhost").mkdir(parents=True)
    (root / "docs").mkdir()

    (root / "folderhost" / "api.py").write_text(
        textwrap.dedent(
            '''
            from fastapi import FastAPI

            app = FastAPI()


            @app.get("/healthz")
            async def healthz():
                return {"ok": True}


            @app.post("/ghost")
            async def ghost():
                return {"ok": True}


            @app.api_route("/info", methods=["GET", "POST"])
            async def info():
                return {}
            '''
        ).lstrip(),
        encoding="utf-8",
    )

    documented = ["/healthz", "/info"]
    if consistent:
        documented.append("/ghost")
    (root / "docs" / "API.md").write_text(
        "# API\n\n" + "\n".join(f"## `POST {path}`" for path in documented) + "\n",
        encoding="utf-8",
    )

    (root / "folderhost" / "config.py").write_text(
        textwrap.dedent(
            '''
            import os

            VERSION = "1.4.0"


            def _bool(name, default):
                return default


            def load():
                return {
                    "root": os.environ.get("FOLDERHOST_ROOT"),
                    "port": int(os.environ.get("FOLDERHOST_PORT") or 8787),
                    "ghost": _bool("FOLDERHOST_GHOST", False),
                }
            '''
        ).lstrip(),
        encoding="utf-8",
    )

    env_lines = ["FOLDERHOST_ROOT=.", "FOLDERHOST_PORT=8787"]
    readme_settings = ["| `FOLDERHOST_ROOT` | | the folder |", "| `FOLDERHOST_PORT` | 8787 | port |"]
    if consistent:
        env_lines.append("FOLDERHOST_GHOST=0")
        readme_settings.append("| `FOLDERHOST_GHOST` | 0 | off |")
    (root / ".env.example").write_text("\n".join(env_lines) + "\n", encoding="utf-8")

    (root / "folderhost" / "mcp_tools.py").write_text(
        textwrap.dedent(
            '''
            TOOLS = [
                {"name": "run_command", "description": "run", "inputSchema": {}},
            ]

            _EXTRA = [
                ("list_trash", "/trash", "trash", {}, []),
            ]

            for _name, _route, _summary, _props, _required in _EXTRA:
                TOOLS.append({"name": _name, "description": _summary})
            '''
        ).lstrip(),
        encoding="utf-8",
    )

    json_names = ["run_command", "list_trash"]
    if not consistent:
        json_names = ["run_command", "list_trash", "ghost_tool"]
    (root / "ai-tools.json").write_text(
        '{"tools": ['
        + ", ".join(f'{{"type": "function", "function": {{"name": "{n}"}}}}' for n in json_names)
        + "]}\n",
        encoding="utf-8",
    )

    (root / "pyproject.toml").write_text(
        '[project]\nname = "folderhost"\nversion = "1.4.0"\n', encoding="utf-8"
    )
    server_version = "1.4.0" if consistent else "0.9.0"
    (root / "mcp_server.py").write_text(
        'INFO = {"serverInfo": {"name": "folderhost", "version": "%s"}}\n' % server_version,
        encoding="utf-8",
    )
    (root / "folderhost" / "hub.py").write_text('VERSION = "1.4.0"\n', encoding="utf-8")

    (root / "README.md").write_text(
        "# folderhost\n\n"
        + "\n".join(readme_settings)
        + "\n\nSee [the API](docs/API.md).\n",
        encoding="utf-8",
    )

    if not consistent:
        (root / "docs" / "ORPHAN.md").write_text("# nothing links here\n", encoding="utf-8")
        (root / "SECURITY.md").write_text(
            "Version audited: **1.2.0**. Suite green.\n", encoding="utf-8"
        )
    return root


def test_checker_passes_a_consistent_repo(tmp_path, capsys):
    """The clean case must be quiet: no false positives on a correct tree."""
    root = build_repo(tmp_path / "repo", consistent=True)
    code, output = run_checker(root, capsys)
    assert code == 0, output
    assert "check_docs: OK" in output


def test_checker_reports_every_kind_of_drift(tmp_path, capsys):
    """One injected disagreement per check, each one named in the output."""
    root = build_repo(tmp_path / "repo", consistent=False)
    code, output = run_checker(root, capsys)

    assert code == 1, f"a broken repo must exit 1, got {code}:\n{output}"
    expected = [
        "/ghost is served by folderhost/api.py but never appears in docs/API.md",
        "FOLDERHOST_GHOST is read by folderhost/config.py but absent from .env.example",
        "FOLDERHOST_GHOST is read by folderhost/config.py but absent from README.md",
        "tool 'ghost_tool' is in ai-tools.json but not in folderhost/mcp_tools.py",
        "mcp_server.py: version is '0.9.0', expected '1.4.0'",
        "docs/ORPHAN.md: not linked from README.md",
        "SECURITY.md:1: Version audited says 1.2.0, current is 1.4.0",
    ]
    missing = [line for line in expected if line not in output]
    assert not missing, "the checker missed:\n" + "\n".join(missing) + f"\n\nfull output:\n{output}"


def test_checker_reports_missing_files_instead_of_crashing(tmp_path, capsys):
    """An empty directory is a disagreement, not a traceback."""
    empty = tmp_path / "empty"
    empty.mkdir()
    code, output = run_checker(empty, capsys)

    assert code == 1, output
    assert "folderhost/api.py: missing" in output
    assert "README.md: missing" in output
    assert "Traceback" not in output


def test_checker_flags_route_suffix_collisions(tmp_path, capsys):
    """/jobs must not be considered documented just because /jobs/list is."""
    module = load_checker()
    text = "## `POST /jobs/list`\n## `POST /jobs/claim`\n"
    assert module.route_mentioned("/jobs/list", text) is True
    assert module.route_mentioned("/jobs", text) is False
    assert module.route_mentioned("/jobs", "## `POST /jobs`\n") is True


def test_checker_treats_settings_as_whole_tokens(tmp_path):
    """FOLDERHOST_JOBS is not documented by a line about FOLDERHOST_JOB_LEASE."""
    module = load_checker()
    text = "FOLDERHOST_JOB_LEASE=300\n"
    assert module.setting_mentioned("FOLDERHOST_JOB_LEASE", text) is True
    assert module.setting_mentioned("FOLDERHOST_JOBS", text) is False


def test_checker_leaves_historical_version_mentions_alone(tmp_path):
    """A version quoted about past behaviour is history, not a stale claim."""
    module = load_checker()
    (tmp_path / "HISTORY.md").write_text(
        "The index used to return `{\"version\": \"1.1.0\"}`, which was a leak.\n"
        "Fixed in 1.2.0; see the note that was added.\n",
        encoding="utf-8",
    )
    report = module.Report()
    with report.group("stale") as group:
        module.stale_version_claims(tmp_path, "1.4.0", group)
    assert report.count == 0, report.render()

"""Phase 3: several roots, one server, and a ceiling per root.

Run with: pytest -q
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from folderhost.api import create_app
from folderhost.config import Config, ConfigError
from folderhost.workspaces import WorkspaceBook, WorkspaceError, weakest

TOKEN = "test-token-1234567890"


def auth(workspace: str | None = None) -> dict[str, str]:
    headers = {"Authorization": f"Bearer {TOKEN}"}
    if workspace:
        headers["X-Folderhost-Workspace"] = workspace
    return headers


@pytest.fixture()
def roots(tmp_path: Path) -> Path:
    """Two folders with a file each, and one file only in the second."""
    app = tmp_path / "app"
    docs = tmp_path / "docs"
    for box in (app, docs):
        box.mkdir()
        (box / "README.md").write_text(f"{box.name} readme\n", encoding="utf-8")
    (docs / "secret.txt").write_text("only here\n", encoding="utf-8")
    return tmp_path


@pytest.fixture()
def config_file(roots: Path) -> Path:
    path = roots / "workspaces.json"
    path.write_text(json.dumps({
        "default": "app",
        "workspaces": [
            {"id": "app", "root": str(roots / "app"), "role": "owner", "label": "The app"},
            {"id": "docs", "root": str(roots / "docs"), "role": "viewer"},
        ],
    }), encoding="utf-8")
    return path


def make(roots: Path, config_file: Path, **kwargs) -> TestClient:
    kwargs.setdefault("approvals", False)
    return TestClient(create_app(Config(root=roots / "app", token=TOKEN,
                                        workspaces_file=config_file, **kwargs)))


# --------------------------------------------------------------------------- #
# the book on its own
# --------------------------------------------------------------------------- #
def test_the_weakest_role_wins():
    assert weakest("owner", "viewer") == "viewer"
    assert weakest("developer", "operator") == "developer"
    assert weakest("owner") == "owner"
    assert weakest("nonsense", "developer") == "developer"


def test_a_workspace_file_is_loaded_and_bad_entries_are_skipped(roots):
    path = roots / "mixed.json"
    path.write_text(json.dumps({
        "default": "good",
        "workspaces": [
            {"id": "good", "root": str(roots / "app"), "role": "developer"},
            {"id": "ghost", "root": str(roots / "nope")},          # missing dir
            {"id": "badrole", "root": str(roots / "docs"), "role": "root"},
            {"id": "", "root": str(roots / "docs")},
            {"id": "good", "root": str(roots / "docs")},           # duplicate
        ],
    }), encoding="utf-8")
    book = WorkspaceBook.from_file(path)
    assert book.ids == ["good"]
    assert book.default_id == "good"
    assert len(book.skipped) == 4


def test_a_file_with_nothing_usable_is_an_error(roots):
    path = roots / "empty.json"
    path.write_text(json.dumps({"workspaces": []}), encoding="utf-8")
    with pytest.raises(WorkspaceError):
        WorkspaceBook.from_file(path)


def test_a_missing_file_is_a_config_error(roots):
    """A bad workspace file stops the server with a sentence, not a traceback."""
    with pytest.raises(ConfigError):
        create_app(Config(root=roots / "app", token=TOKEN,
                          workspaces_file=roots / "nope.json"))


def test_one_root_is_still_a_workspace(roots):
    book = WorkspaceBook.single(roots / "app")
    assert book.ids == ["default"]
    assert book.default.root == (roots / "app").resolve()


# --------------------------------------------------------------------------- #
# over HTTP
# --------------------------------------------------------------------------- #
def test_the_header_selects_the_workspace(roots, config_file):
    client = make(roots, config_file)
    default = client.post("/read", json={"path": "README.md"}, headers=auth()).json()
    other = client.post("/read", json={"path": "README.md"},
                        headers=auth("docs")).json()
    assert default["content"] == "app readme\n"
    assert other["content"] == "docs readme\n"


def test_a_workspace_cannot_reach_into_another(roots, config_file):
    client = make(roots, config_file)
    # the file exists, but in the other workspace
    assert client.post("/read", json={"path": "secret.txt"},
                       headers=auth("app")).status_code == 404
    assert client.post("/read", json={"path": "secret.txt"},
                       headers=auth("docs")).status_code == 200


def test_climbing_out_of_a_workspace_is_refused(roots, config_file):
    client = make(roots, config_file)
    for path in ("../docs/secret.txt", "..", "../../etc/passwd"):
        response = client.post("/read", json={"path": path}, headers=auth("app"))
        assert response.status_code == 403, path


def test_an_unknown_workspace_is_a_400_that_lists_the_real_ones(roots, config_file):
    response = make(roots, config_file).post("/read", json={"path": "README.md"},
                                             headers=auth("nope"))
    assert response.status_code == 400
    assert "unknown workspace" in response.json()["detail"]
    assert "app" in response.json()["detail"] and "docs" in response.json()["detail"]


def test_a_workspace_can_lower_a_role_but_never_raise_it(roots, config_file):
    client = make(roots, config_file)
    # the owner token can write in the owner workspace...
    assert client.post("/write", json={"path": "new.txt", "content": "x"},
                       headers=auth("app")).status_code == 200
    # ...and is a viewer in the read-only one
    refused = client.post("/write", json={"path": "new.txt", "content": "x"},
                          headers=auth("docs"))
    assert refused.status_code == 403
    assert "ceiling: viewer" in refused.json()["detail"]
    assert not (roots / "docs" / "new.txt").exists()


def test_workspaces_lists_what_this_instance_serves(roots, config_file):
    body = make(roots, config_file).post("/workspaces", json={},
                                         headers=auth("docs")).json()
    assert body["default"] == "app"
    assert body["current"] == "docs"
    assert [w["id"] for w in body["workspaces"]] == ["app", "docs"]
    docs = next(w for w in body["workspaces"] if w["id"] == "docs")
    assert docs["role"] == "viewer"
    assert docs["capabilities"] == ["read"]
    assert docs["label"] == "docs"          # no label given, so the id


def test_the_trash_is_per_workspace(roots, config_file):
    # deleted in the writable workspace, and it lands under that root
    client = make(roots, config_file)
    trashed = client.post("/delete", json={"path": "README.md"},
                          headers=auth("app")).json()
    assert trashed["trashed"] is True
    assert not (roots / "app" / "README.md").exists()
    assert (roots / "app" / ".folderhost" / "trash").is_dir()
    assert not (roots / "docs" / ".folderhost" / "trash").exists()


def test_a_single_root_install_is_unchanged(roots):
    client = TestClient(create_app(Config(root=roots / "app", token=TOKEN,
                                          approvals=False)))
    assert client.post("/read", json={"path": "README.md"},
                       headers=auth()).json()["content"] == "app readme\n"
    body = client.post("/workspaces", json={}, headers=auth()).json()
    assert body["default"] == "default" and body["current"] == "default"


# --------------------------------------------------------------------------- #
# the version prefix
# --------------------------------------------------------------------------- #
def test_api_v2_is_the_same_surface(roots, config_file):
    client = make(roots, config_file)
    assert client.get("/api/v2/healthz").status_code == 200
    assert client.post("/api/v2/read", json={"path": "README.md"},
                       headers=auth("docs")).json()["content"] == "docs readme\n"
    # the old address still works
    assert client.post("/read", json={"path": "README.md"},
                       headers=auth("docs")).status_code == 200


def test_api_v2_enforces_the_same_capabilities(roots, config_file):
    client = make(roots, config_file)
    response = client.post("/api/v2/write", json={"path": "x.txt", "content": "y"},
                           headers=auth("docs"))
    assert response.status_code == 403
    assert "cannot write" in response.json()["detail"]


def test_api_v2_needs_the_token_too(roots, config_file):
    assert make(roots, config_file).post("/api/v2/read",
                                         json={"path": "README.md"}).status_code == 401

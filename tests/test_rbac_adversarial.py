"""Adversarial tests for the 1.8.0 role model, the route -> capability table,
and the rule that a request cannot approve itself.

These are negative and boundary tests: almost every one of them asserts that
something is *refused*, and for the right reason.  The three things under test
are:

* **roles** - ``viewer`` < ``developer`` < ``operator`` < ``owner``, each a
  fixed set of capabilities.  The role comes from the token and nowhere else.
* **the route table** - every route names exactly one capability, and a caller
  without it gets ``403`` with a detail of the form ``"alice (viewer) cannot
  write"``.  The detail names the identity and the role, never the token.
* **the approval gate** - ``FOLDERHOST_APPROVALS`` is on by default in this
  release, ``/decide`` needs the ``approve`` capability, and the identity that
  raised a request may not decide it even when it holds ``approve``.

``folderhost/auth.py`` is written by someone else and is not in this tree yet,
so collection currently fails with ImportError.  That is expected; the file is
written against the contract in the release notes, not against an
implementation.  Nothing here stubs the module: a green run means the
integration is really there.

Run with: pytest -q tests/test_rbac_adversarial.py
"""

from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

# The 1.8.0 auth module.  Imported as a module (not for specific names) so a
# rename of any single constant inside it cannot break collection.
from folderhost import auth as fh_auth
from folderhost.api import create_app
from folderhost.config import Config

# Commands that behave identically under /bin/sh, cmd.exe and PowerShell, so
# the suite passes on Windows as well as Linux and macOS.
PY = f'"{sys.executable}"'


def py(code: str) -> str:
    return f'{PY} -c "{code}"'


# --------------------------------------------------------------------------- #
# tokens: one per identity, long enough to look like a real one
# --------------------------------------------------------------------------- #
OWNER_TOKEN = "test-token-1234567890"          # the plain Config(token=...) owner
ALICE_TOKEN = "tok-alice-1234567890"
BOB_TOKEN = "tok-bob-1234567890"
CAROL_TOKEN = "tok-carol-1234567890"
DAVE_TOKEN = "tok-dave-1234567890"
DANA_TOKEN = "tok-dana-1234567890"

ALL_TOKENS = (OWNER_TOKEN, ALICE_TOKEN, BOB_TOKEN, CAROL_TOKEN, DAVE_TOKEN,
              DANA_TOKEN)

#: alice is the viewer used throughout: the weakest role, so a refusal is
#: unambiguous, and the plain token beside it is the owner.
TOKENS = (
    f"alice:{ALICE_TOKEN}:viewer",
    f"bob:{BOB_TOKEN}:developer",
    f"carol:{CAROL_TOKEN}:operator",
)


def auth(token: str = OWNER_TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    jail = tmp_path / "box"
    jail.mkdir()
    (jail / "hello.txt").write_text("hello world\n")
    (jail / "sub").mkdir()
    (jail / "sub" / "nested.txt").write_text("needle in here\n")
    return jail


def make(root: Path, **kwargs) -> TestClient:
    """A client whose plain token is the owner.

    ``approvals`` is off by default here on purpose.  This release turns the
    gate on by default, and a test about a *role* boundary must fail on the
    role, not on a pending click that never comes.  The tests that are about
    the gate pass ``approvals=True`` themselves.
    """
    kwargs.setdefault("named_tokens", TOKENS)
    kwargs.setdefault("approvals", False)
    return TestClient(create_app(Config(root=root, token=OWNER_TOKEN, **kwargs)))


# --------------------------------------------------------------------------- #
# the contract, restated: route -> capability, with a minimal valid body
# --------------------------------------------------------------------------- #
ROUTE_CAPABILITY: dict[str, str] = {
    "/read": "read",
    "/list": "read",
    "/search": "read",
    "/stat": "read",
    "/info": "read",
    "/locks": "read",
    "/trash": "read",
    "/history": "read",
    "/approvals": "read",
    "/write": "write",
    "/patch": "write",
    "/mkdir": "write",
    "/move": "write",
    "/lock": "write",
    "/unlock": "write",
    "/revert": "write",
    "/exec": "exec",
    "/spawn": "process",
    "/processes": "process",
    "/kill": "process",
    "/logs": "process",
    "/delete": "delete",
    "/restore": "delete",
    "/purge": "delete",
    "/decide": "approve",
}

#: The smallest body each route accepts, so a refusal can never be a 422 in
#: disguise.  Every route in the table is a POST; /info is GET-or-POST.
BODY: dict[str, dict] = {
    "/read": {"path": "hello.txt"},
    "/list": {"path": "."},
    "/search": {"pattern": "hello"},
    "/stat": {"path": "hello.txt"},
    "/info": {},
    "/locks": {},
    "/trash": {},
    "/history": {"path": "hello.txt"},
    "/approvals": {},
    "/write": {"path": "written.txt", "content": "written\n"},
    "/patch": {"path": "hello.txt", "old": "hello", "new": "goodbye"},
    "/mkdir": {"path": "newdir"},
    "/move": {"src": "hello.txt", "dst": "moved.txt"},
    "/lock": {"path": "hello.txt"},
    "/unlock": {"path": "hello.txt"},
    "/revert": {"path": "hello.txt", "id": "version-1"},
    "/exec": {"cmd": py("print(1)")},
    "/spawn": {"cmd": py("print(1)")},
    "/processes": {},
    "/kill": {"id": "no-such-process"},
    "/logs": {"id": "no-such-process"},
    "/delete": {"path": "hello.txt"},
    "/restore": {"id": "no-such-trash-entry"},
    "/purge": {"id": "no-such-trash-entry"},
    "/decide": {"id": "no-such-approval", "allow": True},
}

READ_ROUTES = [r for r, c in ROUTE_CAPABILITY.items() if c == "read"]
WRITE_ROUTES = [r for r, c in ROUTE_CAPABILITY.items() if c == "write"]
EXEC_ROUTES = [r for r, c in ROUTE_CAPABILITY.items() if c == "exec"]
PROCESS_ROUTES = [r for r, c in ROUTE_CAPABILITY.items() if c == "process"]
DELETE_ROUTES = [r for r, c in ROUTE_CAPABILITY.items() if c == "delete"]
APPROVE_ROUTES = [r for r, c in ROUTE_CAPABILITY.items() if c == "approve"]


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _detail(response) -> str:
    try:
        return str(response.json().get("detail", ""))
    except Exception:                                   # not JSON at all
        return response.text


def no_token_leaked(response, where: str) -> None:
    """A refusal must never echo a credential back to the caller."""
    body = response.text
    for token in ALL_TOKENS:
        assert token not in body, (
            f"{where}: the response leaked a configured token string; "
            f"refusals and role reports must name identities, never tokens. "
            f"Body was: {body[:300]}"
        )


def assert_refused(response, route: str, identity: str, role: str) -> None:
    """The 403 shape the contract promises for an insufficient capability."""
    assert response.status_code == 403, (
        f"{route}: {identity} ({role}) must be refused with 403 for a "
        f"capability the role does not hold, got {response.status_code}: "
        f"{response.text[:300]}"
    )
    detail = _detail(response)
    assert identity in detail, (
        f"{route}: the refusal detail must name the identity that was refused "
        f"({identity!r}), not the token or the address. Detail: {detail!r}"
    )
    assert role in detail, (
        f"{route}: the refusal detail must name the role in force ({role!r}) "
        f"so the caller knows what to ask for. Detail: {detail!r}"
    )
    no_token_leaked(response, route)


def assert_allowed(response, route: str, identity: str, role: str) -> None:
    assert response.status_code == 200, (
        f"{route}: {identity} ({role}) holds this capability and must be "
        f"allowed, got {response.status_code}: {response.text[:300]}"
    )


def _normalise_capability(value) -> str:
    """Accept a str, an enum, or a one-element collection for a capability."""
    value = getattr(value, "value", value)
    if isinstance(value, (list, tuple, set, frozenset)):
        items = sorted(str(getattr(v, "value", v)).strip().lower() for v in value)
        return ",".join(items)
    return str(value).strip().lower()


def _route_capabilities() -> dict[str, str]:
    """The route -> capability table as the auth module exposes it.

    The constant's name is not pinned by the contract, so the plausible names
    are tried in order; the first non-empty dict wins.
    """
    for attr in ("ROUTE_CAPABILITY", "ROUTE_CAPABILITIES", "ROUTE_ROLES",
                 "ROUTES"):
        table = getattr(fh_auth, attr, None)
        if isinstance(table, dict) and table:
            out: dict[str, str] = {}
            for route, capability in table.items():
                key = "/" + str(route).strip().lower().lstrip("/")
                out[key] = _normalise_capability(capability)
            return out
    raise AssertionError(
        "folderhost.auth exposes no route -> capability table (looked for "
        "ROUTE_CAPABILITY, ROUTE_CAPABILITIES, ROUTE_ROLES, ROUTES). The "
        "release contract requires one mapping from each documented route to "
        "exactly one capability."
    )


def _wait_for_pending(client: TestClient, token: str, timeout: float = 10.0) -> str:
    """Poll /approvals until one request is waiting; return its id."""
    deadline = time.monotonic() + timeout
    last = ""
    while time.monotonic() < deadline:
        response = client.post("/approvals", json={}, headers=auth(token))
        if response.status_code == 200:
            pending = response.json().get("pending") or []
            if pending:
                return pending[0]["id"]
            last = "no pending requests yet"
        else:
            last = f"/approvals returned {response.status_code}: {response.text[:200]}"
        time.sleep(0.05)
    raise AssertionError(
        f"no pending approval appeared within {timeout}s ({last}); the gate "
        f"must record a waiting request so another identity can decide it"
    )


# --------------------------------------------------------------------------- #
# 1. viewer: read everything, write nothing
# --------------------------------------------------------------------------- #
def test_a_viewer_may_read_list_and_stat(root):
    client = make(root, allow_spawn=True)
    for route in READ_ROUTES:
        assert_allowed(client.post(route, json=BODY[route],
                                   headers=auth(ALICE_TOKEN)),
                       route, "alice", "viewer")

    # Not just 200: the read actually happened.
    read = client.post("/read", json={"path": "hello.txt"},
                       headers=auth(ALICE_TOKEN)).json()
    assert read["content"] == "hello world\n", (
        "a viewer's /read must return the file contents, not an empty shell"
    )
    listing = client.post("/list", json={"path": "."},
                          headers=auth(ALICE_TOKEN)).json()
    names = json.dumps(listing)
    assert "hello.txt" in names, "a viewer's /list must show the folder contents"


def test_a_viewer_is_refused_every_write_exec_process_and_delete_route(root):
    client = make(root, allow_spawn=True)
    refused = WRITE_ROUTES + EXEC_ROUTES + PROCESS_ROUTES + DELETE_ROUTES + \
        APPROVE_ROUTES
    assert len(refused) == 16, (
        f"the contract lists 16 routes above read; this test covers {len(refused)}"
    )
    for route in refused:
        assert_refused(client.post(route, json=BODY[route],
                                   headers=auth(ALICE_TOKEN)),
                       route, "alice", "viewer")

    # None of the refusals may have half-happened.
    assert not (root / "written.txt").exists(), (
        "a refused /write must not create the file: the capability check has "
        "to run before the mutation"
    )
    assert not (root / "newdir").exists(), "a refused /mkdir must not create the folder"
    assert (root / "hello.txt").exists(), "a refused /move or /delete must leave the file"
    assert (root / "hello.txt").read_text() == "hello world\n", (
        "a refused /patch must leave the file byte-identical"
    )


# --------------------------------------------------------------------------- #
# 2. developer: read/write/exec/process, no delete, no approve
# --------------------------------------------------------------------------- #
def test_a_developer_may_write_patch_exec_spawn_and_lock(root):
    client = make(root, allow_spawn=True)
    for route in ("/write", "/patch", "/mkdir", "/lock", "/unlock"):
        assert_allowed(client.post(route, json=BODY[route],
                                   headers=auth(BOB_TOKEN)),
                       route, "bob", "developer")

    assert (root / "written.txt").read_text() == "written\n", (
        "a developer's /write must land on disk"
    )
    assert (root / "hello.txt").read_text() == "goodbye world\n", (
        "a developer's /patch must replace the text it was given"
    )

    # /move on the file just written, so the two paths stay independent.
    assert_allowed(client.post("/move", json={"src": "written.txt",
                                               "dst": "moved.txt"},
                               headers=auth(BOB_TOKEN)),
                   "/move", "bob", "developer")
    assert (root / "moved.txt").read_text() == "written\n", (
        "a developer's /move must move the contents, not copy an empty file"
    )

    # /revert needs a real version id; the /patch above left exactly one.
    versions = client.post("/history", json={"path": "hello.txt"},
                           headers=auth(BOB_TOKEN)).json()["versions"]
    assert versions, (
        "a developer's /patch must leave a history version for /revert to use"
    )
    assert_allowed(client.post("/revert", json={"path": "hello.txt",
                                                "id": versions[0]["id"]},
                               headers=auth(BOB_TOKEN)),
                   "/revert", "bob", "developer")
    assert (root / "hello.txt").read_text() == "hello world\n", (
        "a developer's /revert must restore the previous contents"
    )

    spawn = client.post("/spawn", json={"cmd": py("print(1)")},
                        headers=auth(BOB_TOKEN))
    assert_allowed(spawn, "/spawn", "bob", "developer")
    assert_allowed(client.post("/processes", json={}, headers=auth(BOB_TOKEN)),
                   "/processes", "bob", "developer")
    process_id = spawn.json()["id"]
    assert_allowed(client.post("/kill", json={"id": process_id, "force": True},
                               headers=auth(BOB_TOKEN)),
                   "/kill", "bob", "developer")
    assert_allowed(client.post("/logs", json={"id": process_id},
                               headers=auth(BOB_TOKEN)),
                   "/logs", "bob", "developer")


def test_a_developer_is_refused_delete_restore_purge_and_decide(root):
    client = make(root)
    for route in DELETE_ROUTES + APPROVE_ROUTES:
        assert_refused(client.post(route, json=BODY[route],
                                   headers=auth(BOB_TOKEN)),
                       route, "bob", "developer")


# --------------------------------------------------------------------------- #
# 3. operator: adds delete, still no approve
# --------------------------------------------------------------------------- #
def test_an_operator_deletes_and_restores_but_may_not_decide(root):
    client = make(root)
    deleted = client.post("/delete", json={"path": "hello.txt"},
                          headers=auth(CAROL_TOKEN))
    assert_allowed(deleted, "/delete", "carol", "operator")
    assert not (root / "hello.txt").exists(), "an operator's /delete must remove the file"
    trash_id = deleted.json()["trash_id"]

    restored = client.post("/restore", json={"id": trash_id},
                           headers=auth(CAROL_TOKEN))
    assert_allowed(restored, "/restore", "carol", "operator")
    assert (root / "hello.txt").read_text() == "hello world\n", (
        "an operator's /restore must put the file back with its contents"
    )

    assert_refused(client.post("/decide", json=BODY["/decide"],
                               headers=auth(CAROL_TOKEN)),
                   "/decide", "carol", "operator")


# --------------------------------------------------------------------------- #
# 4. owner: everything, including approve
# --------------------------------------------------------------------------- #
def test_the_owner_may_reach_every_route_including_decide(root):
    client = make(root, allow_spawn=True)
    for route in ROUTE_CAPABILITY:
        response = client.post(route, json=BODY[route], headers=auth())
        assert response.status_code != 403, (
            f"{route}: the owner holds every capability and must never be "
            f"refused with 403, got {response.status_code}: "
            f"{response.text[:300]}"
        )
        assert response.status_code != 401, (
            f"{route}: the owner's own token must be accepted, got 401"
        )

    # /decide specifically: 200 and an explicit answer, not a 403.
    decide = client.post("/decide", json={"id": "no-such-approval", "allow": True},
                         headers=auth())
    assert decide.status_code == 200, (
        f"/decide: the owner holds 'approve' and must be allowed, got "
        f"{decide.status_code}: {decide.text[:300]}"
    )
    assert decide.json()["applied"] is False, (
        "an unknown approval id must report applied=false, not pretend to decide"
    )


# --------------------------------------------------------------------------- #
# 5. the refusal detail: identity and role, never the token
# --------------------------------------------------------------------------- #
def test_the_refusal_detail_names_the_identity_and_the_role_not_the_token(root):
    client = make(root)
    response = client.post("/write", json=BODY["/write"], headers=auth(ALICE_TOKEN))
    assert response.status_code == 403, (
        f"/write: alice (viewer) must be refused, got {response.status_code}"
    )
    detail = _detail(response)
    # The workspace is named too, since 1.11.0: a refusal has to say where.
    assert detail.startswith("alice (viewer) cannot write"), (
        "the contract fixes the detail as '<identity> (<role>) cannot "
        f"<capability>', got {detail!r}"
    )
    no_token_leaked(response, "/write refusal")

    # A second identity, to prove the name is read from the token and not
    # hard-coded to the first caller.
    other = client.post("/delete", json=BODY["/delete"], headers=auth(BOB_TOKEN))
    assert other.status_code == 403
    assert _detail(other).startswith("bob (developer) cannot delete"), (
        f"the detail must follow the caller's own identity and role, got "
        f"{_detail(other)!r}"
    )


# --------------------------------------------------------------------------- #
# 6/7. authentication boundaries
# --------------------------------------------------------------------------- #
def test_a_token_not_in_the_book_is_401_exactly_like_a_wrong_password(root):
    unknown = make(root).post("/read", json={"path": "hello.txt"},
                              headers=auth("tok-not-in-the-book-000000"))
    wrong = make(root).post("/read", json={"path": "hello.txt"},
                            headers=auth("wrong-token-0000000000"))
    assert unknown.status_code == 401, (
        f"an unlisted token must be 401 like any bad credential, got "
        f"{unknown.status_code}"
    )
    assert wrong.status_code == 401, (
        f"a wrong password must be 401, got {wrong.status_code}"
    )
    assert _detail(unknown) == _detail(wrong), (
        "an unlisted token and a wrong token must be indistinguishable; "
        f"got {_detail(unknown)!r} vs {_detail(wrong)!r}"
    )
    assert (unknown.headers.get("www-authenticate")
            == wrong.headers.get("www-authenticate")), (
        "both 401s must carry the same WWW-Authenticate challenge"
    )


def test_no_authorization_header_is_401_on_every_route_in_the_table(root):
    """Every route in the table, not just the ones with a guard written by hand.

    A fresh app per route: the throttle locks an address out after repeated
    failures, and this test is about 401, not about 429.
    """
    for route in ROUTE_CAPABILITY:
        response = make(root).post(route, json=BODY[route])
        assert response.status_code == 401, (
            f"{route}: a request with no Authorization header must be 401 "
            f"(authentication comes before authorisation), got "
            f"{response.status_code}: {response.text[:200]}"
        )


# --------------------------------------------------------------------------- #
# 8. no escalation through the body or a header
# --------------------------------------------------------------------------- #
def test_a_viewer_cannot_escalate_through_the_body_or_a_header(root):
    client = make(root)
    attempts = [
        ("role in the body",
         {"json": {**BODY["/write"], "role": "owner"}}),
        ("capabilities in the body",
         {"json": {**BODY["/write"], "capabilities": ["write", "delete"]}}),
        ("role in a header",
         {"json": BODY["/write"],
          "headers": {**auth(ALICE_TOKEN), "X-Folderhost-Role": "owner"}}),
        ("capability in a header",
         {"json": BODY["/write"],
          "headers": {**auth(ALICE_TOKEN),
                     "X-Folderhost-Capability": "write"}}),
        ("a role header and a capability header together",
         {"json": {**BODY["/write"], "capability": "write"},
          "headers": {**auth(ALICE_TOKEN),
                     "X-Folderhost-Role": "owner",
                     "X-Folderhost-Capabilities": "write,delete,approve"}}),
    ]
    for label, kwargs in attempts:
        response = client.post("/write", headers=kwargs.pop("headers", None)
                               or auth(ALICE_TOKEN), **kwargs)
        assert response.status_code == 403, (
            f"/write: a viewer must not escalate by sending {label}; the role "
            f"comes from the token alone. Got {response.status_code}: "
            f"{response.text[:200]}"
        )
        no_token_leaked(response, f"/write escalation via {label}")
    assert not (root / "written.txt").exists(), (
        "no escalation attempt may have written the file"
    )


# --------------------------------------------------------------------------- #
# 9. the two routes that must stay open
# --------------------------------------------------------------------------- #
def test_ui_and_healthz_stay_reachable_without_a_token(root):
    client = make(root)
    health = client.get("/healthz")
    assert health.status_code == 200, (
        f"/healthz must answer a monitor with no token, got {health.status_code}"
    )
    ui = client.get("/ui")
    assert ui.status_code == 200, (
        f"/ui must be served with no token - the widget is where a human gets "
        f"one - got {ui.status_code}"
    )
    # Neither may be gated behind a role either: there is no caller to name.
    assert "text/html" in ui.headers["content-type"], (
        "/ui must still be the HTML widget, not a JSON refusal"
    )


# --------------------------------------------------------------------------- #
# 10. /approvals reports roles without leaking tokens
# --------------------------------------------------------------------------- #
def test_approvals_reports_the_roles_in_force_without_leaking_a_token(root):
    client = make(root)
    response = client.post("/approvals", json={}, headers=auth())
    assert response.status_code == 200, (
        f"/approvals must be readable by any role (read capability), got "
        f"{response.status_code}: {response.text[:200]}"
    )
    text = response.text
    for role in ("viewer", "developer", "operator", "owner"):
        assert role in text, (
            f"/approvals must report the roles in force so a human can see who "
            f"may do what; {role!r} is missing from {text[:400]}"
        )
    for identity in ("alice", "bob", "carol"):
        assert identity in text, (
            f"/approvals must name the configured identities; {identity!r} is "
            f"missing from {text[:400]}"
        )
    no_token_leaked(response, "/approvals")
    assert "tok-" not in text, (
        "/approvals must not carry token material at all, not even a prefix"
    )


# --------------------------------------------------------------------------- #
# 11. a refusal happens before the mutation
# --------------------------------------------------------------------------- #
def test_a_developers_delete_is_refused_and_the_file_survives(root):
    client = make(root)
    before = (root / "hello.txt").read_text()
    response = client.post("/delete", json={"path": "hello.txt"},
                           headers=auth(BOB_TOKEN))
    assert response.status_code == 403, (
        f"/delete: a developer must be refused, got {response.status_code}: "
        f"{response.text[:200]}"
    )
    assert (root / "hello.txt").exists(), (
        "the refusal came after the mutation: the file is gone. The capability "
        "check must run before anything touches the disk."
    )
    assert (root / "hello.txt").read_text() == before, (
        "the file survived but its contents changed, so /delete ran anyway"
    )
    trash = client.post("/trash", json={}, headers=auth()).json()
    assert trash["entries"] == [], (
        f"a refused /delete must not have moved anything to the trash: "
        f"{trash['entries']}"
    )


# --------------------------------------------------------------------------- #
# 12. nobody approves their own request, not even the owner
# --------------------------------------------------------------------------- #
def test_a_request_cannot_approve_itself_even_for_an_owner(root):
    """alice and bob are both owners: capability is not the question here.

    The client is used as a context manager so every request runs on one
    event loop - the waiting /spawn and the /decide that releases it have to
    meet inside the same approval queue.
    """
    app = create_app(Config(
        root=root,
        token=OWNER_TOKEN,
        named_tokens=(f"alice:{ALICE_TOKEN}:owner", f"bob:{BOB_TOKEN}:owner"),
        allow_spawn=True,
        approvals=True,
        approve_routes=("spawn",),
        approval_timeout=20,
        approval_default="deny",
    ))

    outcome: dict[str, object] = {}

    def ask() -> None:
        outcome["response"] = client.post(
            "/spawn", json={"cmd": py("print(1)")}, headers=auth(ALICE_TOKEN)
        )

    with TestClient(app) as client:
        thread = threading.Thread(target=ask, daemon=True)
        thread.start()
        try:
            approval_id = _wait_for_pending(client, ALICE_TOKEN)

            own = client.post("/decide", json={"id": approval_id, "allow": True},
                              headers=auth(ALICE_TOKEN))
            assert own.status_code == 403, (
                "/decide: alice raised this request and holds 'approve', but "
                f"must not decide it herself; got {own.status_code}: "
                f"{own.text[:200]}"
            )
            assert "cannot approve its own request" in _detail(own), (
                "the self-approval refusal must say so, so the caller knows to "
                f"ask somebody else. Detail: {_detail(own)!r}"
            )

            other = client.post("/decide", json={"id": approval_id, "allow": True},
                                headers=auth(BOB_TOKEN))
            assert other.status_code == 200, (
                f"/decide: a different owner must be able to release the "
                f"request, got {other.status_code}: {other.text[:200]}"
            )
            assert other.json()["applied"] is True, (
                "the second owner's allow was not applied to the waiting request"
            )
        finally:
            thread.join(timeout=25)

        assert not thread.is_alive(), (
            "the waiting /spawn never returned after a different owner approved it"
        )
        spawned = outcome.get("response")
        assert spawned is not None and spawned.status_code == 200, (
            f"the approved /spawn must run, got "
            f"{getattr(spawned, 'status_code', 'no response')}: "
            f"{getattr(spawned, 'text', '')[:200]}"
        )
        client.post("/kill", json={"id": spawned.json()["id"], "force": True},
                    headers=auth())


# --------------------------------------------------------------------------- #
# 13. a role refusal never starts anything
# --------------------------------------------------------------------------- #
def test_a_spawn_refused_by_role_never_creates_a_process(root):
    client = make(root, allow_spawn=True)
    response = client.post("/spawn", json={"cmd": py("print(1)")},
                           headers=auth(ALICE_TOKEN))
    assert_refused(response, "/spawn", "alice", "viewer")
    assert "approv" not in _detail(response).lower(), (
        "/spawn was refused for the wrong reason: this is a capability "
        f"refusal, not an approval timeout. Detail: {_detail(response)!r}"
    )
    processes = client.post("/processes", json={}, headers=auth()).json()
    assert processes["processes"] == [], (
        f"a /spawn refused for lack of 'process' must leave the registry "
        f"empty, found {processes['processes']}"
    )


# --------------------------------------------------------------------------- #
# 14. reading the trash is not restoring from it
# --------------------------------------------------------------------------- #
def test_a_viewer_reads_trash_and_history_but_cannot_restore_or_revert(root):
    client = make(root)
    assert_allowed(client.post("/trash", json={}, headers=auth(ALICE_TOKEN)),
                   "/trash", "alice", "viewer")
    assert_allowed(client.post("/history", json={"path": "hello.txt"},
                               headers=auth(ALICE_TOKEN)),
                   "/history", "alice", "viewer")
    assert_refused(client.post("/restore", json={"id": "anything"},
                               headers=auth(ALICE_TOKEN)),
                   "/restore", "alice", "viewer")
    assert_refused(client.post("/revert",
                               json={"path": "hello.txt", "id": "anything"},
                               headers=auth(ALICE_TOKEN)),
                   "/revert", "alice", "viewer")


# --------------------------------------------------------------------------- #
# 15. the refusal is auditable
# --------------------------------------------------------------------------- #
def test_a_scope_refusal_is_audited_as_scope_denied(root):
    audit_path = root.parent / "audit.jsonl"
    client = make(root, audit_log=audit_path)
    response = client.post("/write", json=BODY["/write"],
                           headers=auth(ALICE_TOKEN))
    assert response.status_code == 403, (
        f"/write: alice (viewer) must be refused, got {response.status_code}"
    )

    assert audit_path.is_file(), (
        "an audit log was configured but the refusal wrote nothing to it"
    )
    records = []
    for line in audit_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    denials = [r for r in records if r.get("action") == "scope_denied"]
    assert denials, (
        "a role refusal must be logged with action 'scope_denied' so an "
        f"operator can see who tried what; actions seen: "
        f"{[r.get('action') for r in records]}"
    )
    assert any(r.get("agent") == "alice" or "alice" in json.dumps(r)
               for r in denials), (
        f"the scope_denied record must name the identity that was refused: "
        f"{denials}"
    )


# --------------------------------------------------------------------------- #
# boundary: the table itself, and the default role of a two-field entry
# --------------------------------------------------------------------------- #
def test_the_route_table_assigns_every_documented_route_its_capability(root):
    table = _route_capabilities()
    wrong = {route: (table.get(route), capability)
             for route, capability in ROUTE_CAPABILITY.items()
             if table.get(route) != capability}
    assert not wrong, (
        "the route -> capability table disagrees with the contract; "
        f"route: (table, contract) = {wrong}"
    )
    missing = [r for r in ROUTE_CAPABILITY if r not in table]
    assert not missing, (
        f"these documented routes have no capability entry, so they would fall "
        f"through to whatever the default is: {missing}"
    )


def test_a_two_field_named_token_is_a_developer(root):
    """``name:token`` has no role field, and the documented default is developer."""
    client = make(root, named_tokens=(f"dana:{DANA_TOKEN}",))
    assert_allowed(client.post("/write", json=BODY["/write"],
                               headers=auth(DANA_TOKEN)),
                   "/write", "dana", "developer")
    assert_allowed(client.post("/exec", json=BODY["/exec"],
                               headers=auth(DANA_TOKEN)),
                   "/exec", "dana", "developer")
    assert_refused(client.post("/delete", json=BODY["/delete"],
                               headers=auth(DANA_TOKEN)),
                   "/delete", "dana", "developer")
    assert_refused(client.post("/decide", json=BODY["/decide"],
                               headers=auth(DANA_TOKEN)),
                   "/decide", "dana", "developer")

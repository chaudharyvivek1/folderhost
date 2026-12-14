"""Tests for capability-scoped roles and the token book.

Run with: pytest -q
"""

from __future__ import annotations

import pytest

from folderhost.auth import (
    CAPABILITIES,
    DEFAULT_ROLE,
    ROLE_CAPABILITIES,
    Identity,
    PermissionDenied,
    TokenBook,
)

OWNER = "owner-token-1234567890"
ALICE = "alice-token-1234567890"
BOB = "bob-token-1234567890"


def book(*named: str, default_token: str | None = None) -> TokenBook:
    """A token book with the default token plus whatever entries a test needs."""
    return TokenBook(default_token, named)


# --------------------------------------------------------------------------- #
# the capability table
# --------------------------------------------------------------------------- #
def test_the_capability_set_is_closed_and_non_empty():
    assert CAPABILITIES == frozenset(
        {"read", "write", "exec", "process", "delete", "approve"}
    )
    assert isinstance(CAPABILITIES, frozenset)


@pytest.mark.parametrize(
    "role, expected",
    [
        ("viewer", frozenset({"read"})),
        ("developer", frozenset({"read", "write", "exec", "process"})),
        ("operator", frozenset({"read", "write", "exec", "process", "delete"})),
        ("owner", CAPABILITIES),
    ],
)
def test_role_capability_sets_are_exactly_these(role, expected):
    assert ROLE_CAPABILITIES[role] == expected


def test_every_role_is_listed_and_no_role_holds_an_unknown_capability():
    assert set(ROLE_CAPABILITIES) == {"viewer", "developer", "operator", "owner"}
    for role, caps in ROLE_CAPABILITIES.items():
        assert caps <= CAPABILITIES, f"{role} claims a capability that is not gated"


def test_only_the_owner_may_approve():
    assert [r for r, caps in ROLE_CAPABILITIES.items() if "approve" in caps] == ["owner"]


def test_only_the_owner_and_operator_may_delete():
    assert sorted(r for r, caps in ROLE_CAPABILITIES.items()
                  if "delete" in caps) == ["operator", "owner"]


# --------------------------------------------------------------------------- #
# can / require, across the whole matrix
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("role", sorted(ROLE_CAPABILITIES))
@pytest.mark.parametrize("capability", sorted(CAPABILITIES))
def test_can_answers_for_every_role_and_capability(role, capability):
    who = Identity(name="tester", role=role)
    assert who.can(capability) is (capability in ROLE_CAPABILITIES[role])


@pytest.mark.parametrize("role", sorted(ROLE_CAPABILITIES))
@pytest.mark.parametrize("capability", sorted(CAPABILITIES))
def test_require_raises_only_where_can_says_no(role, capability):
    who = Identity(name="tester", role=role)
    if capability in ROLE_CAPABILITIES[role]:
        assert who.require(capability) is None      # silent when permitted
    else:
        with pytest.raises(PermissionDenied):
            who.require(capability)


@pytest.mark.parametrize("role", sorted(ROLE_CAPABILITIES))
def test_capabilities_property_matches_the_table(role):
    assert Identity(name="tester", role=role).capabilities == ROLE_CAPABILITIES[role]


def test_require_names_the_identity_and_the_capability():
    with pytest.raises(PermissionDenied) as excinfo:
        Identity(name="alice", role="developer").require("delete")
    assert str(excinfo.value) == "alice (developer) cannot delete"


def test_an_unknown_role_fails_closed():
    # Identity is constructible by hand, so this branch is reachable; a role
    # nobody wrote down must grant nothing rather than everything.
    who = Identity(name="ghost", role="superuser")
    assert who.capabilities == frozenset()
    assert who.can("read") is False
    with pytest.raises(PermissionDenied):
        who.require("read")


def test_an_unknown_capability_is_never_granted():
    owner = Identity(name="owner", role="owner")
    assert owner.can("sudo") is False
    with pytest.raises(PermissionDenied):
        owner.require("sudo")


# --------------------------------------------------------------------------- #
# parsing FOLDERHOST_TOKENS
# --------------------------------------------------------------------------- #
def test_three_part_entry_carries_its_role():
    who = book(f"alice:{ALICE}:viewer").resolve(ALICE)
    assert who == Identity(name="alice", role="viewer")
    assert who.can("read") is True
    assert who.can("write") is False


def test_two_part_entry_defaults_to_developer():
    who = book(f"alice:{ALICE}").resolve(ALICE)
    assert who == Identity(name="alice", role=DEFAULT_ROLE)
    assert DEFAULT_ROLE == "developer"
    # The narrowing that matters: a named token is no longer an owner.
    assert who.can("delete") is False
    assert who.can("approve") is False


@pytest.mark.parametrize(
    "entry",
    [
        "alice",                    # no token at all
        f"alice:{ALICE}:admin",     # role nobody defined
        f"alice:{ALICE}:Developer",  # roles are lowercase; not guessed
        f":{ALICE}:developer",      # empty name
        "alice::developer",         # empty token
        "alice:   :developer",      # whitespace-only token
        "   :tok:developer",        # whitespace-only name
        "",                         # empty entry from a trailing comma
        "   ",
        f"alice : bob:{ALICE}:developer",   # colon-space in the name
        f"alice:{ALICE}:developer:extra",   # ambiguous trailing field
        "a" * 40 + f":{ALICE}:developer",   # name longer than the cap
    ],
)
def test_malformed_entries_are_skipped_not_guessed(entry):
    who = book(entry).resolve(ALICE)
    assert who is None
    assert book(entry).identities() == []


def test_a_skipped_entry_does_not_hide_the_good_ones():
    parsed = book("broken", f"bob:{BOB}:operator", "also-broken:tok:admin")
    assert parsed.resolve(BOB) == Identity(name="bob", role="operator")
    assert [i["name"] for i in parsed.identities()] == ["bob"]


def test_surrounding_whitespace_is_trimmed():
    who = book(f"  alice : {ALICE} : viewer  ").resolve(ALICE)
    assert who == Identity(name="alice", role="viewer")


def test_a_duplicate_name_keeps_the_last_entry():
    # Duplicate names are a config mistake, but the later line is the one
    # someone edited most recently, so it wins - and the earlier token stops
    # working, rather than two tokens quietly sharing one name.
    parsed = book(f"alice:{ALICE}:viewer", f"alice:{BOB}:owner")
    assert parsed.resolve(BOB) == Identity(name="alice", role="owner")
    assert parsed.resolve(ALICE) is None
    assert parsed.by_name("alice") == Identity(name="alice", role="owner")
    assert [i["name"] for i in parsed.identities()] == ["alice"]


def test_two_names_may_share_one_token_and_the_last_match_wins():
    # Not a configuration anyone wants, but resolve() walks the whole list and
    # keeps the last match, so the later entry is the one reported.
    parsed = book(f"alice:{ALICE}:viewer", f"bob:{ALICE}:operator")
    assert parsed.resolve(ALICE) == Identity(name="bob", role="operator")


# --------------------------------------------------------------------------- #
# the default token
# --------------------------------------------------------------------------- #
def test_the_default_token_is_the_owner():
    who = book(default_token=OWNER).resolve(OWNER)
    assert who == Identity(name="owner", role="owner")
    assert who.capabilities == CAPABILITIES


def test_an_absent_default_token_adds_nothing():
    parsed = book(f"alice:{ALICE}:viewer")
    assert parsed.by_name("owner") is None
    assert [i["name"] for i in parsed.identities()] == ["alice"]
    assert TokenBook(None).resolve(OWNER) is None


def test_a_blank_default_token_is_ignored():
    assert TokenBook("   ").resolve("   ") is None
    assert TokenBook("   ").identities() == []


def test_the_owner_token_and_named_tokens_coexist():
    parsed = book(f"alice:{ALICE}:viewer", default_token=OWNER)
    assert parsed.resolve(OWNER).role == "owner"
    assert parsed.resolve(ALICE).role == "viewer"
    assert [i["name"] for i in parsed.identities()] == ["alice", "owner"]


# --------------------------------------------------------------------------- #
# resolve
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("presented", [None, ""])
def test_nothing_presented_resolves_to_nobody(presented):
    assert book(f"alice:{ALICE}", default_token=OWNER).resolve(presented) is None


@pytest.mark.parametrize(
    "presented",
    ["nope", ALICE + "x", ALICE[:-1], ALICE.upper(), " " + ALICE, ALICE + "\n"],
)
def test_a_wrong_token_resolves_to_nobody(presented):
    assert book(f"alice:{ALICE}:developer").resolve(presented) is None


def test_resolve_returns_an_identity_not_a_name():
    who = book(f"alice:{ALICE}:operator").resolve(ALICE)
    assert isinstance(who, Identity)
    assert (who.name, who.role) == ("alice", "operator")


def test_by_name_finds_an_identity_and_never_a_token():
    parsed = book(f"alice:{ALICE}:viewer", default_token=OWNER)
    assert parsed.by_name("alice") == Identity(name="alice", role="viewer")
    assert parsed.by_name("owner") == Identity(name="owner", role="owner")
    assert parsed.by_name("nobody") is None
    assert parsed.by_name(ALICE) is None        # a token is not a name


# --------------------------------------------------------------------------- #
# identities() and as_dict()
# --------------------------------------------------------------------------- #
def test_identities_never_leak_a_token():
    parsed = book(f"alice:{ALICE}:viewer", f"bob:{BOB}", default_token=OWNER)
    listing = parsed.identities()
    blob = repr(listing)
    for token in (ALICE, BOB, OWNER):
        assert token not in blob
    assert all("token" not in key for entry in listing for key in entry)


def test_identities_lists_every_name_with_its_role():
    parsed = book(f"bob:{BOB}:operator", f"alice:{ALICE}:viewer",
                  default_token=OWNER)
    listed = parsed.identities()
    assert [(i["name"], i["role"]) for i in listed] == [
        ("alice", "viewer"), ("bob", "operator"), ("owner", "owner")]
    assert [i["capabilities"] for i in listed] == [
        ["read"],
        ["delete", "exec", "process", "read", "write"],
        sorted(CAPABILITIES),
    ]
    # expiry bookkeeping rides along, but never the token itself
    assert all("expires_in_s" in i for i in listed)


def test_as_dict_shape():
    entry = Identity(name="alice", role="developer").as_dict()
    assert set(entry) == {"name", "role", "capabilities", "issued_at",
                          "expires_at", "expires_in_s"}
    assert entry["name"] == "alice"
    assert entry["role"] == "developer"


def test_as_dict_capabilities_are_a_sorted_list():
    caps = Identity(name="owner", role="owner").as_dict()["capabilities"]
    assert isinstance(caps, list)
    assert caps == sorted(caps)
    assert set(caps) == CAPABILITIES


def test_as_dict_is_a_fresh_dict_each_time():
    who = Identity(name="alice", role="viewer")
    first, second = who.as_dict(), who.as_dict()
    first["capabilities"].append("delete")
    assert second["capabilities"] == ["read"]
    assert who.can("delete") is False


def test_identity_is_frozen_and_hashable():
    who = Identity(name="alice", role="viewer")
    with pytest.raises(Exception):
        who.role = "owner"       # type: ignore[misc]
    assert {who, Identity(name="alice", role="viewer")} == {who}

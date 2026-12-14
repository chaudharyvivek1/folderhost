"""Phase 13: deployment profiles and the honesty of their claims.

Run with: pytest -q

What is asserted here is the refusal behaviour, not a slogan.  Every profile
either starts on a machine that actually satisfies it, or refuses and says why -
and ``/info`` never describes any of them as fully isolated, because none of them
is.
"""

from __future__ import annotations

import pytest

from folderhost import profiles
from folderhost.profiles import (
    ENV_ALLOW_ELEVATED,
    ENV_PROFILE,
    PROFILE_NAMES,
    Probe,
    Profile,
    ProfileError,
    StartupRefused,
    check,
    describe,
    profile_from_env,
    resolve,
    satisfied,
    startup_guard,
)

#: Words that would turn an honest limitation into a false promise.
OVERCLAIMS = (
    "complete process isolation",
    "completely isolated",
    "fully isolated",
    "full isolation",
    "total isolation",
    "cannot escape",
    "unbreakable",
)


def plain() -> Probe:
    """An ordinary unprivileged account with no sandbox - the common case."""
    return Probe(elevated=False, sandbox="none", account="fhagent",
                 is_admin_account=False)


# --------------------------------------------------------------------------- #
# resolve
# --------------------------------------------------------------------------- #
def test_three_profiles_are_named() -> None:
    assert PROFILE_NAMES == ("personal", "shared", "hardened")


@pytest.mark.parametrize("name", ["personal", "shared", "hardened"])
def test_resolve_returns_the_named_profile(name: str) -> None:
    profile = resolve(name)
    assert isinstance(profile, Profile)
    assert profile.name == name
    assert profile.requirements, "a profile with no stated requirements is a slogan"
    assert profile.isolation


def test_resolve_is_case_and_space_insensitive() -> None:
    assert resolve("  HARDENED ").name == "hardened"


def test_unknown_profile_raises_profile_error() -> None:
    with pytest.raises(ProfileError) as caught:
        resolve("paranoid")
    message = str(caught.value)
    assert "paranoid" in message
    # the operator is told what the valid answers are
    for name in PROFILE_NAMES:
        assert name in message


def test_unknown_profile_is_a_profile_error_not_a_keyerror() -> None:
    """``resolve`` is called from startup; a KeyError there is a traceback."""
    with pytest.raises(ProfileError):
        resolve("personel")
    with pytest.raises(ProfileError):
        resolve("none")
    # an empty setting is the default, not a typo to be punished
    assert resolve("").name == profiles.DEFAULT_PROFILE == "personal"
    assert resolve(None).name == "personal"
    assert resolve("   ").name == "personal"


# --------------------------------------------------------------------------- #
# personal
# --------------------------------------------------------------------------- #
def test_personal_starts_for_an_ordinary_account() -> None:
    ok, problems = satisfied("personal", plain(), {})
    assert ok is True
    assert problems == []


def test_personal_refuses_elevated_without_the_opt_in() -> None:
    probe = Probe(elevated=True, sandbox="none", account="root",
                  is_admin_account=True)
    ok, problems = satisfied("personal", probe, {})
    assert ok is False
    assert len(problems) == 1
    assert ENV_ALLOW_ELEVATED in problems[0]
    assert "root/Administrator" in problems[0]


def test_personal_allows_elevated_only_with_the_opt_in() -> None:
    probe = Probe(elevated=True, sandbox="none", account="root",
                  is_admin_account=True)
    for value in ("1", "true", "YES", "on"):
        ok, problems = satisfied("personal", probe, {ENV_ALLOW_ELEVATED: value})
        assert ok is True, value
        assert problems == []


def test_personal_opt_in_does_not_turn_into_a_mitigation() -> None:
    """The opt-in allows the start; it must not rewrite the description."""
    probe = Probe(elevated=True, sandbox="none", account="root",
                  is_admin_account=True)
    info = describe("personal", probe, {ENV_ALLOW_ELEVATED: "1"})
    assert info["satisfied"] is True
    assert info["elevated"] is True
    assert "root/Administrator" in info["privileges"]
    assert any("not a mitigation" in line for line in info["limitations"])


def test_personal_opt_in_of_zero_is_not_consent() -> None:
    probe = Probe(elevated=True, sandbox="none", account="root",
                  is_admin_account=True)
    for value in ("0", "false", "no", "", "  "):
        ok, _ = satisfied("personal", probe, {ENV_ALLOW_ELEVATED: value})
        assert ok is False, value


# --------------------------------------------------------------------------- #
# shared
# --------------------------------------------------------------------------- #
def test_shared_starts_for_a_dedicated_unprivileged_account() -> None:
    ok, problems = satisfied("shared", plain(), {})
    assert ok is True
    assert problems == []


def test_shared_refused_when_elevated() -> None:
    probe = Probe(elevated=True, sandbox="none", account="root",
                  is_admin_account=True)
    ok, problems = satisfied("shared", probe, {})
    assert ok is False
    assert any("must not run elevated" in p for p in problems)


def test_shared_refused_on_the_admin_account_even_when_not_elevated() -> None:
    """A non-elevated shell in an Administrator's session is still that person."""
    probe = Probe(elevated=False, sandbox="none", account="vivek",
                  is_admin_account=True)
    ok, problems = satisfied("shared", probe, {})
    assert ok is False
    assert any("administrator account" in p for p in problems)


def test_shared_refused_when_the_account_cannot_be_determined() -> None:
    probe = Probe(elevated=False, sandbox="none", account="",
                  is_admin_account=False)
    ok, problems = satisfied("shared", probe, {})
    assert ok is False
    assert any("could not be determined" in p for p in problems)


def test_shared_opt_in_does_not_rescue_an_elevated_process() -> None:
    """FOLDERHOST_ALLOW_ELEVATED belongs to personal; shared must not honour it."""
    probe = Probe(elevated=True, sandbox="none", account="root",
                  is_admin_account=True)
    ok, _ = satisfied("shared", probe, {ENV_ALLOW_ELEVATED: "1"})
    assert ok is False


def test_shared_does_not_require_a_sandbox() -> None:
    """It is a separate account, not a sandbox - so bwrap is not a condition."""
    ok, _ = satisfied("shared", plain(), {})
    assert ok is True


# --------------------------------------------------------------------------- #
# hardened
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("sandbox", ["bwrap", "docker", "Docker", " bwrap "])
def test_hardened_starts_when_the_sandbox_is_verified(sandbox: str) -> None:
    probe = Probe(elevated=False, sandbox=sandbox, account="fhagent")
    ok, problems = satisfied("hardened", probe, {})
    assert ok is True
    assert problems == []


def test_hardened_unsatisfied_without_a_sandbox() -> None:
    ok, problems = satisfied("hardened", plain(), {})
    assert ok is False
    assert len(problems) == 1
    assert "sandbox is 'none'" in problems[0]
    assert "docker compose up" in problems[0]
    assert "bwrap" in problems[0]


def test_hardened_unsatisfied_for_a_sandbox_it_cannot_verify() -> None:
    probe = Probe(elevated=False, sandbox="firejail", account="fhagent")
    ok, problems = satisfied("hardened", probe, {})
    assert ok is False
    assert "firejail" in problems[0]


def test_hardened_is_not_satisfied_by_being_unprivileged() -> None:
    """An ordinary account is not a container, however safe it feels."""
    assert satisfied("hardened", plain(), {})[0] is False


# --------------------------------------------------------------------------- #
# check(): every unmet requirement, not the first
# --------------------------------------------------------------------------- #
def test_check_returns_every_unmet_requirement() -> None:
    """Root, on the admin account, with no sandbox: two problems in shared."""
    probe = Probe(elevated=True, sandbox="none", account="root",
                  is_admin_account=True)
    problems = check("shared", probe, {})
    assert len(problems) == 2
    assert any("elevated" in p for p in problems)
    assert any("administrator account" in p for p in problems)
    # each one is a sentence, not a fragment
    for problem in problems:
        assert problem[0].isupper()
        assert len(problem.split()) >= 8


def test_check_returns_a_list_even_when_satisfied() -> None:
    assert check("personal", plain(), {}) == []


def test_check_accepts_a_profile_object_or_a_name() -> None:
    probe = Probe(elevated=True, sandbox="none", account="root",
                  is_admin_account=True)
    assert check(resolve("shared"), probe, {}) == check("shared", probe, {})


def test_satisfied_and_check_never_disagree() -> None:
    probes = [
        plain(),
        Probe(elevated=True, sandbox="none", account="root", is_admin_account=True),
        Probe(elevated=False, sandbox="docker", account="fhagent"),
        Probe(elevated=False, sandbox="none", account=""),
    ]
    for name in PROFILE_NAMES:
        for probe in probes:
            ok, problems = satisfied(name, probe, {})
            assert ok == (check(name, probe, {}) == [])
            assert ok == (problems == [])


def test_check_takes_env_from_the_process_when_none_is_passed(monkeypatch) -> None:
    monkeypatch.setenv(ENV_ALLOW_ELEVATED, "1")
    probe = Probe(elevated=True, sandbox="none", account="root",
                  is_admin_account=True)
    assert check("personal", probe) == []


# --------------------------------------------------------------------------- #
# describe(): never a false promise
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("name", PROFILE_NAMES)
def test_describe_never_claims_full_isolation(name: str) -> None:
    probe = Probe(elevated=True, sandbox="none", account="root",
                  is_admin_account=True)
    info = describe(name, probe, {})
    blob = " ".join([
        str(info["isolation"]),
        str(info["privileges"]),
        " ".join(info["limitations"]),
    ]).lower()
    for claim in OVERCLAIMS:
        assert claim not in blob, f"{name} claims {claim!r}"
    # and it always admits there is something it does not do
    assert info["limitations"], f"{name} lists no limitations"


def test_describe_shape() -> None:
    info = describe("shared", plain(), {})
    for key in ("profile", "satisfied", "unmet", "requirements", "isolation",
                "limitations", "privileges", "elevated", "sandbox",
                "account", "is_admin_account"):
        assert key in info, key
    assert info["profile"] == "shared"
    assert info["satisfied"] is True
    assert info["unmet"] == []
    assert isinstance(info["requirements"], list)
    assert isinstance(info["limitations"], list)


def test_describe_shared_says_account_not_sandbox() -> None:
    info = describe("shared", plain(), {})
    assert "not a sandbox" in info["isolation"]
    assert "separate account" in info["isolation"]


def test_describe_hardened_says_verified_at_startup() -> None:
    info = describe("hardened", Probe(elevated=False, sandbox="docker",
                                      account="fhagent"), {})
    assert "container isolation, verified at startup" == info["isolation"]


def test_describe_personal_says_native_execution() -> None:
    info = describe("personal", plain(), {})
    assert "native execution" in info["isolation"]
    assert "not confined" in info["isolation"]


def test_describe_reports_the_unmet_list_when_refusing() -> None:
    probe = Probe(elevated=True, sandbox="none", account="root",
                  is_admin_account=True)
    info = describe("hardened", probe, {})
    assert info["satisfied"] is False
    assert info["unmet"] == check("hardened", probe, {})
    assert info["unmet"]


def test_describe_privileges_track_elevation() -> None:
    elevated = describe("personal", Probe(elevated=True, sandbox="none",
                                          account="root", is_admin_account=True),
                        {})
    ordinary = describe("personal", plain(), {})
    assert "root/Administrator" in elevated["privileges"]
    assert "ordinary user account" in ordinary["privileges"]
    assert elevated["privileges"] != ordinary["privileges"]


def test_describe_rejects_an_unknown_profile() -> None:
    with pytest.raises(ProfileError):
        describe("rootless", plain(), {})


# --------------------------------------------------------------------------- #
# FOLDERHOST_PROFILE
# --------------------------------------------------------------------------- #
def test_profile_defaults_to_personal_when_the_setting_is_absent() -> None:
    assert profile_from_env({}).name == "personal"
    assert profiles.DEFAULT_PROFILE == "personal"


def test_profile_is_read_from_the_environment(monkeypatch) -> None:
    monkeypatch.setenv(ENV_PROFILE, "hardened")
    assert profile_from_env().name == "hardened"
    assert profile_from_env({ENV_PROFILE: "shared"}).name == "shared"


def test_a_bad_setting_is_refused_at_startup_not_ignored() -> None:
    with pytest.raises(ProfileError):
        profile_from_env({ENV_PROFILE: "yolo"})


# --------------------------------------------------------------------------- #
# startup_guard(): the refusal a caller can print
# --------------------------------------------------------------------------- #
def test_startup_guard_passes_a_satisfied_profile() -> None:
    chosen = startup_guard("personal", plain(), {})
    assert chosen.name == "personal"


def test_startup_guard_raises_with_the_whole_list() -> None:
    probe = Probe(elevated=True, sandbox="none", account="root",
                  is_admin_account=True)
    with pytest.raises(StartupRefused) as caught:
        startup_guard("shared", probe, {})
    error = caught.value
    assert error.profile == "shared"
    assert len(error.problems) == 2
    message = str(error)
    assert "refusing to start" in message
    assert "docs/PRODUCTION.md" in message
    for problem in error.problems:
        assert problem in message


def test_startup_refused_is_a_profile_error() -> None:
    """So a caller that already handles ProfileError needs no new branch."""
    assert issubclass(StartupRefused, ProfileError)


def test_startup_guard_reads_the_profile_from_env_when_not_given() -> None:
    with pytest.raises(StartupRefused):
        startup_guard(None, plain(), {ENV_PROFILE: "hardened"})
    assert startup_guard(None, plain(), {ENV_PROFILE: "personal"}).name == "personal"


def test_startup_guard_accepts_a_profile_object() -> None:
    assert startup_guard(resolve("shared"), plain(), {}).name == "shared"


# --------------------------------------------------------------------------- #
# the live probe
# --------------------------------------------------------------------------- #
def test_current_probe_never_raises_and_is_a_probe() -> None:
    probe = profiles.current_probe(sandbox="docker")
    assert isinstance(probe, Probe)
    assert probe.sandbox == "docker"
    assert isinstance(probe.elevated, bool)
    assert isinstance(probe.is_admin_account, bool)


def test_current_probe_reports_what_the_test_suite_is_not() -> None:
    """No assertion about being root - only that 'none' is not dressed up."""
    probe = profiles.current_probe(sandbox="none", elevated=False)
    assert probe.sandbox == "none"
    assert probe.elevated is False


def test_probe_normalises_its_fields() -> None:
    probe = Probe(sandbox="  DOCKER ", account=" fhagent ")
    assert probe.sandbox == "docker"
    assert probe.account == "fhagent"
    assert Probe(sandbox="").sandbox == "none"


def test_detect_sandbox_does_not_claim_one() -> None:
    """Without a marker or bubblewrap the answer is 'none', not a guess."""
    value = profiles.detect_sandbox()
    assert value in ("none", "bwrap", "docker")


def test_admin_account_names() -> None:
    assert profiles._is_admin_account("root", False) is True
    assert profiles._is_admin_account("Administrator", False) is True
    assert profiles._is_admin_account("fhagent", False) is False
    # elevation is the tie-breaker when the name tells us nothing
    assert profiles._is_admin_account("fhagent", True) is True


def test_profile_as_dict_is_plain_data() -> None:
    data = resolve("hardened").as_dict()
    assert data["name"] == "hardened"
    assert isinstance(data["requirements"], list)
    assert isinstance(data["limitations"], list)
    assert data["isolation"]

"""Deployment profiles: three named answers to "what is the boundary here?".

Every protection in the API sits on top of a shell that inherits the rights of
the account running the server.  The path jail bounds the *API*; it does not
bound a *process*.  So the honest question an operator has to answer before
opening the tunnel is not "which flags" but "what is the boundary", and there
are exactly three answers worth supporting:

``personal``
    Native execution on your own machine, as your own account.  Useful, and
    honest about what it is.  If the account happens to be privileged (root,
    Administrator) the profile refuses to start until the operator says so in
    writing, with ``FOLDERHOST_ALLOW_ELEVATED=1``.  That opt-in is a record that
    somebody accepted the blast radius, not a mitigation.

``shared``
    A dedicated unprivileged account, with ACLs on the workspace folder.  The
    operating system's own file permissions become the boundary.  It refuses to
    start when the process is elevated, because then there is no boundary at
    all.  This is *a separate account, not a sandbox*: a kernel or interpreter
    exploit that escapes the account still reaches the machine.

``hardened``
    Container isolation - Docker or bubblewrap - verified at startup.  If the
    sandbox cannot be verified, the profile refuses to start.  It is still not
    complete process isolation: a container shares the host kernel, and a
    container started with ``--privileged`` or a host bind-mount of ``/`` gives
    back most of what it claims to take away.

Nothing in this module claims more than the table above.  :func:`describe`
exists so that ``/info`` can repeat those words to the operator instead of a
reassuring adjective, and the startup path uses :func:`check` so a refusal lists
*every* unmet requirement rather than the first one it tripped over - an
operator fixing three things should learn all three at once.

Standard library only, and no POSIX-only call: the same module has to import and
run on Windows.  The process facts come from an injected :class:`Probe`, which
keeps the decision logic testable without being root and without a container.
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

__all__ = [
    "ENV_PROFILE",
    "ENV_ALLOW_ELEVATED",
    "DEFAULT_PROFILE",
    "PROFILE_NAMES",
    "SANDBOXES",
    "ProfileError",
    "StartupRefused",
    "Probe",
    "Profile",
    "PROFILES",
    "resolve",
    "check",
    "satisfied",
    "describe",
    "profile_from_env",
    "current_probe",
    "startup_guard",
]

#: The setting that selects a profile.  Unset means ``personal``.
ENV_PROFILE = "FOLDERHOST_PROFILE"

#: The personal-profile opt-in for a privileged account.
ENV_ALLOW_ELEVATED = "FOLDERHOST_ALLOW_ELEVATED"

DEFAULT_PROFILE = "personal"

#: Sandbox values that count as verified isolation for the hardened profile.
SANDBOXES = ("docker", "bwrap")

_TRUTHY = {"1", "true", "yes", "on"}


class ProfileError(RuntimeError):
    """An unknown profile name, or a profile that cannot be honoured."""


class StartupRefused(ProfileError):
    """The chosen profile is not satisfied, so the server must not start.

    ``problems`` carries every unmet requirement, so a caller can print the
    whole list instead of one line at a time.
    """

    def __init__(self, profile: str, problems: list[str]) -> None:
        self.profile = profile
        self.problems = list(problems)
        detail = "\n".join(f"  - {p}" for p in self.problems)
        super().__init__(
            f"refusing to start: the '{profile}' profile is not satisfied.\n{detail}\n"
            f"Fix the items above, choose another {ENV_PROFILE}, or read "
            f"docs/PRODUCTION.md for what each profile actually provides."
        )


# --------------------------------------------------------------------------- #
# what the process looks like from the outside
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Probe:
    """The facts a profile decision is made from.

    Injected rather than discovered, so the logic can be tested on any machine.
    :func:`current_probe` builds one from the running process.
    """

    elevated: bool = False
    sandbox: str = "none"          # "none" | "bwrap" | "docker"
    account: str = ""
    is_admin_account: bool = False

    def __post_init__(self) -> None:
        # normalise without fighting the frozen dataclass
        object.__setattr__(self, "sandbox", (self.sandbox or "none").strip().lower())
        object.__setattr__(self, "account", (self.account or "").strip())


def _truthy(env: Mapping[str, str], name: str) -> bool:
    raw = env.get(name)
    if raw is None:
        return False
    return str(raw).strip().lower() in _TRUTHY


def _as_env(env: Mapping[str, str] | None) -> Mapping[str, str]:
    return os.environ if env is None else env


# --------------------------------------------------------------------------- #
# the profiles
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Profile:
    """One deployment profile.

    ``requirements`` is the operator-facing list, always the same regardless of
    the machine, so ``/info`` can show what the profile *asks for* next to what
    it actually *got*.  ``_checks`` pairs each requirement with the predicate
    that decides it; a predicate returns a sentence when the requirement is
    unmet, or ``None`` when it holds.
    """

    name: str
    requirements: list[str] = field(default_factory=list)
    isolation: str = ""
    limitations: list[str] = field(default_factory=list)
    _checks: list[Callable[[Probe, Mapping[str, str]], str | None]] = field(
        default_factory=list, repr=False, compare=False)

    def satisfied(self, env: Mapping[str, str] | None = None,
                  probe: Probe | None = None) -> tuple[bool, list[str]]:
        """``(True, [])`` or ``(False, every unmet requirement)``."""
        problems = check(self, probe or Probe(), env)
        return (not problems, problems)

    def as_dict(self) -> dict[str, Any]:
        return {"name": self.name, "requirements": list(self.requirements),
                "isolation": self.isolation, "limitations": list(self.limitations)}


# -- personal ---------------------------------------------------------------- #
def _personal_elevated_opted_in(probe: Probe, env: Mapping[str, str]) -> str | None:
    if not probe.elevated:
        return None
    if _truthy(env, ENV_ALLOW_ELEVATED):
        return None
    return (
        "The personal profile runs commands natively, and this process has "
        "root/Administrator rights: a command through /exec can change anything "
        f"on this machine. Set {ENV_ALLOW_ELEVATED}=1 to accept that, or run as "
        "an unprivileged account (shared profile) or in a container "
        "(hardened profile)"
    )


# -- shared ------------------------------------------------------------------ #
def _shared_not_elevated(probe: Probe, env: Mapping[str, str]) -> str | None:
    if not probe.elevated:
        return None
    return (
        "The shared profile must not run elevated, but this process has "
        "root/Administrator rights, so the account boundary does not exist. "
        "Start folderhost as the dedicated account instead, for example "
        "'sudo -u fhagent python -m folderhost up', or use the hardened profile"
    )


def _shared_dedicated_account(probe: Probe, env: Mapping[str, str]) -> str | None:
    if not probe.account:
        return (
            "The shared profile needs a dedicated unprivileged account, and the "
            "account name could not be determined, so that cannot be verified. "
            "Run folderhost as the dedicated account, or set FOLDERHOST_ACCOUNT "
            "to its name"
        )
    if probe.is_admin_account:
        return (
            f"The shared profile needs a dedicated unprivileged account, but "
            f"'{probe.account}' is an administrator account on this machine. "
            "Create one (on Linux: 'sudo useradd --system --create-home "
            "--shell /usr/sbin/nologin fhagent'; on Windows: 'net user fhagent "
            "<password> /add') and run folderhost as it, with ACLs on the "
            "workspace folder"
        )
    return None


# -- hardened ---------------------------------------------------------------- #
def _hardened_sandbox_verified(probe: Probe, env: Mapping[str, str]) -> str | None:
    if probe.sandbox in SANDBOXES:
        return None
    if probe.sandbox == "none":
        return (
            "The hardened profile requires verified container isolation and none "
            "was detected (sandbox is 'none'). Run the Docker image "
            "(docker compose up) or install bubblewrap and set "
            "FOLDERHOST_SANDBOX=bwrap; the hardened profile refuses to start "
            "without one"
        )
    return (
        f"The hardened profile requires verified container isolation (Docker or "
        f"bubblewrap), but the sandbox reported as '{probe.sandbox}' is not one "
        "this build can verify. Use FOLDERHOST_SANDBOX=bwrap, or the Docker "
        "image, which is itself the jail"
    )


PROFILES: dict[str, Profile] = {
    "personal": Profile(
        name="personal",
        requirements=[
            "commands run natively, with the rights of the account running the "
            "server",
            f"a privileged account (root/Administrator) is permitted only with "
            f"an explicit operator opt-in: {ENV_ALLOW_ELEVATED}=1",
        ],
        isolation=(
            "native execution: commands run with the rights of this account and "
            "are not confined by a sandbox"
        ),
        limitations=[
            "there is no kernel boundary between a command and the rest of the "
            "machine: anything this account can read or write is reachable",
            "the path jail bounds the API, not the shell, so a command can read "
            "SSH keys, cloud credentials and browser profiles this account owns",
            "the opt-in is a record of a decision, not a mitigation",
        ],
        _checks=[_personal_elevated_opted_in],
    ),
    "shared": Profile(
        name="shared",
        requirements=[
            "the process must not run elevated (no root, no Administrator)",
            "the process must run as a dedicated unprivileged account, not the "
            "machine's administrator account",
            "that account's file permissions and ACLs on the workspace folder "
            "are what keep a command inside it",
        ],
        isolation=(
            "a separate account, not a sandbox: the operating system's file "
            "permissions are the boundary"
        ),
        limitations=[
            "a separate account is not a sandbox: a kernel or interpreter escape "
            "reaches the whole machine, because the kernel is shared",
            "everything that account can read is reachable by any command it "
            "runs, so secrets must be kept outside its reach, not just outside "
            "the workspace",
            "ACLs are only as good as the ones you set; startup verifies the "
            "account, not the ACLs",
        ],
        _checks=[_shared_not_elevated, _shared_dedicated_account],
    ),
    "hardened": Profile(
        name="hardened",
        requirements=[
            "commands must run inside verified container isolation: Docker or "
            "bubblewrap",
            "the sandbox must be verified at startup; if it cannot be, the "
            "server refuses to start",
        ],
        isolation="container isolation, verified at startup",
        limitations=[
            "container isolation is verified at startup, not continuously",
            "a container shares the host kernel, so a kernel exploit is not "
            "contained by it",
            "a container started with --privileged, or with the host filesystem "
            "bind-mounted in, provides far less than the name suggests",
            "network egress from inside the container is a separate decision "
            "(FOLDERHOST_SANDBOX_NET)",
        ],
        _checks=[_hardened_sandbox_verified],
    ),
}

PROFILE_NAMES: tuple[str, ...] = tuple(PROFILES)


# --------------------------------------------------------------------------- #
# the API
# --------------------------------------------------------------------------- #
def resolve(name: str | None) -> Profile:
    """The profile called ``name``; the default when it is empty or ``None``."""
    key = (name or "").strip().lower() or DEFAULT_PROFILE
    try:
        return PROFILES[key]
    except KeyError:
        raise ProfileError(
            f"unknown {ENV_PROFILE} {name!r}: expected one of "
            f"{', '.join(PROFILE_NAMES)}"
        ) from None


def check(profile: Profile | str, probe: Probe | None = None,
          env: Mapping[str, str] | None = None) -> list[str]:
    """Every unmet requirement, as a sentence an operator can act on.

    All of them, not the first: a refusal that names one problem at a time makes
    an operator iterate, and the third attempt is where people start disabling
    the check instead of fixing the machine.
    """
    chosen = resolve(profile) if isinstance(profile, str) else profile
    facts = probe or Probe()
    values = _as_env(env)
    problems: list[str] = []
    for predicate in chosen._checks:
        problem = predicate(facts, values)
        if problem:
            problems.append(problem)
    return problems


def satisfied(profile: Profile | str, probe: Probe | None = None,
              env: Mapping[str, str] | None = None) -> tuple[bool, list[str]]:
    """Convenience wrapper around :func:`check`."""
    chosen = resolve(profile) if isinstance(profile, str) else profile
    problems = check(chosen, probe, env)
    return (not problems, problems)


def _privileges(probe: Probe) -> str:
    if probe.elevated:
        return (
            "this process has root/Administrator rights: a command through "
            "/exec can change anything on this machine"
        )
    return (
        "this process runs as an ordinary user account: a command through /exec "
        "can change anything that account can reach, and nothing more"
    )


def describe(profile: Profile | str, probe: Probe | None = None,
             env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """The ``/info`` payload for the chosen profile.

    Deliberately unflattering: the isolation line says what the profile *is*
    ("a separate account, not a sandbox"), never that the process is fully
    isolated, and ``limitations`` is always populated.
    """
    chosen = resolve(profile) if isinstance(profile, str) else profile
    facts = probe or Probe()
    problems = check(chosen, facts, env)
    return {
        "profile": chosen.name,
        "satisfied": not problems,
        "unmet": problems,
        "requirements": list(chosen.requirements),
        "isolation": chosen.isolation,
        "limitations": list(chosen.limitations),
        "privileges": _privileges(facts),
        "elevated": bool(facts.elevated),
        "sandbox": facts.sandbox,
        "account": facts.account,
        "is_admin_account": bool(facts.is_admin_account),
    }


def profile_from_env(env: Mapping[str, str] | None = None) -> Profile:
    """The profile named by ``FOLDERHOST_PROFILE``; ``personal`` when unset."""
    return resolve(_as_env(env).get(ENV_PROFILE))


# --------------------------------------------------------------------------- #
# the live process
# --------------------------------------------------------------------------- #
def _in_container() -> bool:
    """Best effort: a marker file, or an environment a container sets."""
    values = os.environ
    if values.get("FOLDERHOST_CONTAINER", "").strip():
        return True
    if values.get("container", "").strip():
        return True
    for marker in ("/.dockerenv", "/run/.containerenv"):
        try:
            if os.path.exists(marker):
                return True
        except OSError:  # pragma: no cover - unreadable root, treat as no
            pass
    return False


def detect_sandbox() -> str:
    """``"docker"``, ``"bwrap"`` or ``"none"``, without trusting a claim.

    ``FOLDERHOST_SANDBOX`` is honoured first (an operator can state the truth),
    then container markers, then whether bubblewrap is on PATH.  The
    authoritative answer for a running server stays ``/selftest``.
    """
    declared = (os.environ.get("FOLDERHOST_SANDBOX") or "").strip().lower()
    if declared in SANDBOXES:
        return declared
    if _in_container():
        return "docker"
    if declared != "none" and shutil.which("bwrap"):
        return "bwrap"
    return "none"


def _account() -> str:
    for name in ("FOLDERHOST_ACCOUNT", "USER", "USERNAME", "LOGNAME"):
        value = (os.environ.get(name) or "").strip()
        if value:
            return value
    try:
        import getpass

        return (getpass.getuser() or "").strip()
    except Exception:  # noqa: BLE001 - no user is a fact, not a failure
        return ""


def _is_admin_account(account: str, elevated: bool) -> bool:
    """Whether this account is *the* administrator account, best effort.

    ``root`` and ``Administrator`` are the two names that mean it everywhere;
    beyond that only a live elevation check can tell, and that is what
    ``elevated`` already reports.  Being wrong here costs a refusal, not a
    breach - the shared profile refuses to start rather than guessing.
    """
    if account.strip().lower() in {"root", "administrator", "admin"}:
        return True
    return elevated


def current_probe(sandbox: str | None = None,
                  elevated: bool | None = None) -> Probe:
    """A :class:`Probe` for the running process.

    Import of :mod:`folderhost.reliability` is deferred so that this module
    stays importable on its own, and so that tests can build probes by hand.
    """
    if elevated is None:
        try:
            from .reliability import is_elevated

            elevated = bool(is_elevated())
        except Exception:  # noqa: BLE001 - not knowing is not being elevated
            elevated = False
    account = _account()
    return Probe(
        elevated=bool(elevated),
        sandbox=(sandbox or detect_sandbox()),
        account=account,
        is_admin_account=_is_admin_account(account, bool(elevated)),
    )


def startup_guard(profile: Profile | str | None = None,
                  probe: Probe | None = None,
                  env: Mapping[str, str] | None = None) -> Profile:
    """Resolve the profile and refuse to start if it is not satisfied.

    Returns the :class:`Profile` when everything holds; raises
    :class:`StartupRefused` (a :class:`ProfileError`) carrying every unmet
    requirement otherwise.  Call this once, before the server binds a port.
    """
    values = _as_env(env)
    chosen = profile if isinstance(profile, Profile) else resolve(
        profile if profile is not None else values.get(ENV_PROFILE))
    problems = check(chosen, probe or current_probe(), values)
    if problems:
        raise StartupRefused(chosen.name, problems)
    return chosen

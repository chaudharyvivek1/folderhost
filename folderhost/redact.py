"""Strip credentials out of a command line before it reaches the audit log.

The audit log is the one place a command is written to disk verbatim, so it is
also the one place a bearer token or a database password would survive for
ever.  :func:`redact` is therefore called once per command, on the way into
the log, and it removes the secret while keeping the shape of the command -
flags, quoting, spacing and word order - so the log still reads like the
command somebody actually ran.

Design notes:

* Every pattern in :data:`SECRET_PATTERNS` carries exactly one named group,
  ``secret``, whose span is the only part replaced.  Everything outside that
  span is preserved byte for byte, including quotes the shell would have
  eaten.
* A bare long random token is deliberately *not* redacted.  An audit log is
  read by humans chasing an incident, and a rule like "any 32-character
  alphanumeric word is a secret" would blank out commit SHAs, container ids,
  hashes and base64 file names - turning a readable log into noise.  The
  secret is worth hiding only when the command says what it is; the shapes
  below are the ones that say so.
* Nothing here raises.  Redaction runs while a request is being logged, so a
  surprise must not turn into a 500.
"""

from __future__ import annotations

import re

#: The value of a secret, optionally wrapped in one layer of quotes.
#:
#: The surrounding quotes are *outside* the ``secret`` group on purpose: the
#: splice in :func:`_replace` keeps them, so ``--password="hunter2"`` becomes
#: ``--password="***"`` rather than losing its quoting.  Values stop at
#: whitespace and at the shell/URL punctuation that could follow them.
_VALUE = r"""["']?(?P<secret>[^\s"';,&|]+)["']?"""

# Commands whose ``-p`` really does mean "password".  ``-p`` on its own is far
# more often something else - ``mkdir -p src/app``, ``cp -p``, ``docker run -p
# 8080:80``, ``psql -p 5432`` - so it is only treated as a secret in the
# context of a command that documents it that way.  Anything else keeps its
# ``-p`` untouched: mangling ordinary commands in the log costs more than the
# occasional missed password on a tool that is not listed here.
_PASSWORD_COMMANDS = r"(?:mysql|mysqldump|mariadb|mariadb-dump|sshpass)"

#: ``(label, compiled pattern)`` pairs, applied in order.  The labels exist so
#: a test (or a reader) can point at one rule instead of the whole module.
SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    # 1. Authorization: Bearer <token> - any case of the header name, and the
    #    "token" scheme that security.extract_token() also accepts.
    (
        "authorization-bearer",
        re.compile(
            r"(?i)\bauthorization\s*:\s*(?:bearer|token)\s+" + _VALUE
        ),
    ),
    # 2. Any header whose name ends in "token": X-Folderhost-Token, X-Api-Token,
    #    X-Access-Token, a bare "Token:" or "access_token:".
    #
    #    Two branches, because "ends in token:" on its own is too eager: it
    #    would redact a commit message like 'rotate token: done'.  So either
    #    the name is hyphenated (the shape every real header has), or it starts
    #    the string / follows a quote, bracket or comma - which is where a
    #    header appears in "-H 'Token: ...'" and in {"token": "..."} - but not
    #    after a plain space inside prose.  The cost is a bare "token:" buried
    #    mid-sentence going unredacted; the benefit is that ordinary commit
    #    messages and echo lines stay readable.
    (
        "token-header",
        re.compile(
            r"(?i)(?:(?<![\w.-])[\"']?[\w.-]+-token[\"']?\s*:\s*"
            r"|(?:^|[\"'\[{,])[\"']?[\w.-]*token[\"']?\s*:\s*)"
            + _VALUE
        ),
    ),
    # 3. Credentials carried in a URL: postgres://user:pass@host,
    #    https://user:token@host, redis://:pass@host.  The scheme and the
    #    user name stay - only the password half goes.
    (
        "url-credentials",
        re.compile(
            r"(?i)\b[a-z][a-z0-9+.\-]*://[^\s/@:]*:(?P<secret>[^\s/@]+)(?=@)"
        ),
    ),
    # 4. --password <v> and --password=<v>.  Unambiguous, so no context needed.
    (
        "password-flag",
        re.compile(r"(?i)--password(?:\s+|=)" + _VALUE),
    ),
    # 5. -p <v> and -p<v>, but only after a command that uses -p as a password.
    (
        "short-password-flag",
        re.compile(
            r"(?i)(?<![\w.\-])" + _PASSWORD_COMMANDS +
            r"\b[^|;&\n]*?\s-p\s*[\"']?(?P<secret>[^\s\"';,&|\-][^\s\"';,&|]*)"
        ),
    ),
    # 6. --token, --api-key, --secret, --access-key and friends, space or "="
    #    form.  Long flags, so a bare word match is safe here.
    (
        "secret-flag",
        re.compile(
            r"(?i)--(?:token|api-key|apikey|access-key|access-token|"
            r"secret|client-secret)(?:\s+|=)" + _VALUE
        ),
    ),
    # 7. key=value in a query string or an inline assignment.  The lookbehind
    #    keeps this away from --flags (handled above) and from compound names
    #    like FOO_TOKEN=, which rule 8 owns.
    (
        "key-value",
        re.compile(
            r"(?i)(?<![-\w])(?:password|passwd|token|secret|api_key|apikey|"
            r"access_token|client_secret)=" + _VALUE
        ),
    ),
    # 8. Environment assignments: FOO_TOKEN=xyz, DB_PASSWORD=..., AWS_SECRET_
    #    ACCESS_KEY=...  The variable name is kept so the log shows which
    #    setting was handed over.
    (
        "env-assignment",
        re.compile(
            r"(?i)(?<![\w.\-])[A-Za-z_][A-Za-z0-9_]*"
            r"(?:_TOKEN|_SECRET|_PASSWORD|_PASSWD|_KEY|_API_KEY|_APIKEY|"
            r"_ACCESS_TOKEN|_CLIENT_SECRET)=" + _VALUE
        ),
    ),
    # 9. A bare provider key with no label in front of it.  These have a
    #    fixed, distinctive shape, so the pattern is the evidence: a Stripe
    #    key, a GitHub token, an AWS key id, a Slack token, a Google API key,
    #    a JWT, and a PEM private key.  Rule 8 catches FOO_TOKEN=; this
    #    catches `echo sk_live_...` and `git clone https://ghp_...@...`.
    (
        "provider-key",
        re.compile(
            r"(?<![\w-])(?P<secret>"
            r"sk_(?:live|test)_[A-Za-z0-9]{10,}"          # Stripe
            r"|rk_(?:live|test)_[A-Za-z0-9]{10,}"         # Stripe restricted
            r"|gh[pousr]_[A-Za-z0-9]{20,}"                # GitHub
            r"|github_pat_[A-Za-z0-9_]{20,}"              # GitHub fine-grained
            r"|AKIA[0-9A-Z]{16}"                          # AWS key id
            r"|ASIA[0-9A-Z]{16}"                          # AWS temporary
            r"|xox[baprs]-[A-Za-z0-9-]{10,}"              # Slack
            r"|AIza[0-9A-Za-z_\-]{30,}"                   # Google API key
            r"|eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"  # JWT
            r"|-----BEGIN [A-Z ]*PRIVATE KEY-----"        # PEM
            r")"
        ),
    ),
)


def _replace(match: re.Match[str], placeholder: str) -> str:
    """Rebuild one match with only the ``secret`` span swapped out."""
    whole = match.group(0)
    start, end = match.span("secret")
    offset = match.start()
    if start < 0 or end < 0:
        return whole
    if whole[start - offset:end - offset] == placeholder:
        # Already redacted.  Skipping keeps redact() idempotent in a stronger
        # sense than "same bytes out": looks_secret() also stops reporting a
        # line it has already cleaned.
        return whole
    return whole[: start - offset] + placeholder + whole[end - offset:]


def redact(text: str, placeholder: str = "***") -> str:
    """Return ``text`` with any credential replaced by ``placeholder``.

    Pure: no state is read or written, and the same input always gives the
    same output.  Cheap enough for every audit line - a handful of compiled
    patterns run once per command, not once per byte.
    """
    if not isinstance(text, str) or not text:
        return text
    original = text
    try:
        for _label, pattern in SECRET_PATTERNS:
            text = pattern.sub(lambda m: _replace(m, placeholder), text)
    except Exception:  # noqa: BLE001 - logging must never break a request
        # Substitution on a str should not fail; if it somehow does, hand back
        # what we were given rather than a half-processed line.
        return original
    return text


def looks_secret(text: str) -> bool:
    """True when :func:`redact` would change ``text``.

    Used by callers that want to warn ("this command carries a token") without
    building the redacted string first.
    """
    if not isinstance(text, str) or not text:
        return False
    return redact(text) != text

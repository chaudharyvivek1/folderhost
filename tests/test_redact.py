"""Tests for folderhost.redact - the audit-log scrubber.

Run with: pytest -q tests/test_redact.py

Each test names one shape of credential and asserts the exact string that
should end up in the log.  The "ordinary commands" table matters as much as
the positive cases: a scrubber that mangles ``mkdir -p src/app`` is worse than
no scrubber at all, because nobody can read the log afterwards.
"""

from __future__ import annotations

import time

import pytest

from folderhost.redact import SECRET_PATTERNS, looks_secret, redact

#: Every ordinary command here must survive untouched.
ORDINARY = (
    "git status",
    "npm install --save-dev typescript",
    "mkdir -p src/app",
    "python -m pytest -q",
    "docker run -p 8080:80 nginx",
    "curl https://example.com",
    "psql -h localhost -U app -d billing",
    "cp -p src/app.py src/app.bak",
    "git commit -m 'rotate token: done' --allow-empty",
    "tar -czf out.tgz -C src .",
    "mysql -u root -h db.internal billing",
)


# --------------------------------------------------------------------------- #
# 1. Authorization: Bearer <token>
# --------------------------------------------------------------------------- #
def test_bearer_token_redacted():
    assert redact('curl -H "Authorization: Bearer abc123def456" https://api.example.com') == (
        'curl -H "Authorization: Bearer ***" https://api.example.com'
    )


def test_bearer_header_is_case_insensitive():
    assert redact('curl -H "authorization: bearer abc123" https://x') == (
        'curl -H "authorization: bearer ***" https://x'
    )


def test_token_scheme_redacted():
    # security.extract_token() accepts "token" as well as "bearer".
    assert redact('curl -H "Authorization: token ghp_abcdef" https://x') == (
        'curl -H "Authorization: token ***" https://x'
    )


# --------------------------------------------------------------------------- #
# 2. *-Token: headers
# --------------------------------------------------------------------------- #
def test_folderhost_token_header_redacted():
    assert redact('curl -H "X-Folderhost-Token: 9f8e7d6c" http://localhost:8000/exec') == (
        'curl -H "X-Folderhost-Token: ***" http://localhost:8000/exec'
    )


def test_other_token_header_redacted():
    assert redact('curl -H "X-Api-Token: zzz111" http://x') == (
        'curl -H "X-Api-Token: ***" http://x'
    )


def test_bare_token_header_redacted():
    assert redact("Token: abc123") == "Token: ***"


# --------------------------------------------------------------------------- #
# 3. --password / -p
# --------------------------------------------------------------------------- #
def test_password_flag_space_form():
    assert redact("mysql -u root --password hunter2 billing") == (
        "mysql -u root --password *** billing"
    )


def test_password_flag_equals_form():
    assert redact("mysql -u root --password=hunter2 billing") == (
        "mysql -u root --password=*** billing"
    )


def test_short_password_flag_after_known_command():
    assert redact("mysqldump -u root -p hunter2 billing > dump.sql") == (
        "mysqldump -u root -p *** billing > dump.sql"
    )


def test_short_password_flag_attached_after_known_command():
    assert redact("mysql -u root -phunter2 billing") == "mysql -u root -p*** billing"


def test_short_password_flag_for_sshpass():
    assert redact("sshpass -p s3cret ssh me@host") == "sshpass -p *** ssh me@host"


def test_short_p_flag_of_mkdir_is_left_alone():
    # The whole reason -p needs a command context: this must not be touched.
    assert redact("mkdir -p src/app") == "mkdir -p src/app"


def test_short_p_port_flag_is_left_alone():
    assert redact("docker run -p 8080:80 nginx") == "docker run -p 8080:80 nginx"


# --------------------------------------------------------------------------- #
# 4. --token, --api-key, --secret, --access-key
# --------------------------------------------------------------------------- #
def test_token_flag_space_form():
    assert redact("cli --token abc123 --run") == "cli --token *** --run"


def test_api_key_flag_equals_form():
    assert redact("cli --api-key=sk-live-9999") == "cli --api-key=***"


def test_secret_flag_keeps_quotes():
    assert redact('cli --secret "hunter2"') == 'cli --secret "***"'


def test_access_key_flag():
    assert redact("cli --access-key AKIA1234") == "cli --access-key ***"


# --------------------------------------------------------------------------- #
# 5. key=value and env assignments
# --------------------------------------------------------------------------- #
def test_query_string_password_redacted():
    assert redact('curl "https://api.example.com/v1?password=hunter2&page=2"') == (
        'curl "https://api.example.com/v1?password=***&page=2"'
    )


def test_query_string_token_redacted():
    assert redact("curl 'https://x/v1?access_token=abc123&page=2'") == (
        "curl 'https://x/v1?access_token=***&page=2'"
    )


def test_env_token_assignment_redacted():
    assert redact("FOO_TOKEN=xyz123 make deploy") == "FOO_TOKEN=*** make deploy"


def test_env_password_assignment_redacted():
    assert redact("DB_PASSWORD=hunter2 python manage.py migrate") == (
        "DB_PASSWORD=*** python manage.py migrate"
    )


def test_env_secret_key_assignment_redacted():
    assert redact("AWS_SECRET_ACCESS_KEY=abc/def+ghi aws s3 ls") == (
        "AWS_SECRET_ACCESS_KEY=*** aws s3 ls"
    )


# --------------------------------------------------------------------------- #
# 6. Credentials in URLs
# --------------------------------------------------------------------------- #
def test_postgres_url_password_redacted():
    assert redact("psql postgres://app:hunter2@db.internal:5432/billing") == (
        "psql postgres://app:***@db.internal:5432/billing"
    )


def test_https_url_password_redacted():
    assert redact("curl https://user:tok123@example.com/x") == (
        "curl https://user:***@example.com/x"
    )


def test_redis_url_without_user_redacted():
    assert redact("redis-cli -u redis://:hunter2@cache:6379") == (
        "redis-cli -u redis://:***@cache:6379"
    )


def test_url_without_credentials_untouched():
    assert redact("curl https://user@example.com/x") == "curl https://user@example.com/x"


# --------------------------------------------------------------------------- #
# 7. A bare long token is deliberately not redacted
# --------------------------------------------------------------------------- #
def test_bare_long_token_is_not_redacted():
    # Documented non-goal: blanking every 32-char hex word would eat commit
    # SHAs, container ids and hashes out of the log.
    cmd = "deploy --key 3f9a8b7c6d5e4f3a2b1c0d9e8f7a6b5c"
    assert redact(cmd) == cmd
    assert looks_secret(cmd) is False


def test_commit_sha_untouched():
    assert redact("git show 3f9a8b7c6d5e4f3a2b1c0d9e8f7a6b5c1e2d3c4b") == (
        "git show 3f9a8b7c6d5e4f3a2b1c0d9e8f7a6b5c1e2d3c4b"
    )


# --------------------------------------------------------------------------- #
# ordinary commands
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("cmd", ORDINARY)
def test_ordinary_commands_unchanged(cmd):
    assert redact(cmd) == cmd
    assert looks_secret(cmd) is False


# --------------------------------------------------------------------------- #
# more than one secret
# --------------------------------------------------------------------------- #
def test_two_secrets_in_one_command_both_redacted():
    cmd = "mysql -u root -h db --password=hunter2 && psql postgres://a:b@c/d"
    assert redact(cmd) == "mysql -u root -h db --password=*** && psql postgres://a:***@c/d"


def test_two_headers_both_redacted():
    cmd = 'curl -H "Authorization: Bearer abc" -H "X-Token: def" http://x'
    assert redact(cmd) == 'curl -H "Authorization: Bearer ***" -H "X-Token: ***" http://x'


# --------------------------------------------------------------------------- #
# position in the string
# --------------------------------------------------------------------------- #
def test_secret_at_start_of_string():
    assert redact("TOKEN=abc123 curl http://x") == "TOKEN=*** curl http://x"


def test_secret_at_end_of_string():
    assert redact("curl -H 'Authorization: Bearer abc123'") == (
        "curl -H 'Authorization: Bearer ***'"
    )


def test_secret_alone():
    assert redact("--password=hunter2") == "--password=***"


# --------------------------------------------------------------------------- #
# properties
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("cmd", (
    'curl -H "Authorization: Bearer abc123" http://x',
    "mysql -u root --password hunter2 billing",
    "FOO_TOKEN=xyz123 make deploy",
    "psql postgres://app:hunter2@db/billing",
    "redis-cli -u redis://:hunter2@cache:6379",
))
def test_idempotent(cmd):
    once = redact(cmd)
    assert redact(once) == once
    assert looks_secret(once) is False


def test_empty_string():
    assert redact("") == ""
    assert looks_secret("") is False


def test_whitespace_only_string():
    assert redact("   ") == "   "


def test_no_whitespace_edge_cases():
    assert redact("--password=") == "--password="
    assert redact("Authorization: Bearer ") == "Authorization: Bearer "


def test_custom_placeholder():
    assert redact("mysql -u root --password hunter2", placeholder="[redacted]") == (
        "mysql -u root --password [redacted]"
    )


def test_large_command_does_not_blow_up():
    filler = "echo " + ("x" * 200 + " ") * 50
    cmd = "mysql -u root --password hunter2 billing && " + filler
    assert len(cmd) >= 10_000
    started = time.perf_counter()
    out = redact(cmd)
    elapsed = time.perf_counter() - started
    assert "hunter2" not in out
    assert out.endswith(filler)
    assert elapsed < 0.5, f"redact() took {elapsed:.3f}s on a 10 KB command"


def test_secret_substring_never_survives():
    secret = "s3cr3t-T0KEN-9f8e7d"
    commands = (
        f'curl -H "Authorization: Bearer {secret}" http://x',
        f"mysql -u root --password {secret} billing",
        f"FOO_TOKEN={secret} make deploy",
        f"psql postgres://app:{secret}@db/billing",
        f"cli --token {secret}",
        f'curl "http://x/?api_key={secret}"',
    )
    for cmd in commands:
        out = redact(cmd)
        assert secret not in out, cmd
        assert "***" in out, cmd


# --------------------------------------------------------------------------- #
# module shape
# --------------------------------------------------------------------------- #
def test_secret_patterns_is_labelled_tuple():
    assert isinstance(SECRET_PATTERNS, tuple)
    labels = [label for label, _ in SECRET_PATTERNS]
    assert len(labels) == len(set(labels)), "labels must be unique"
    for label, pattern in SECRET_PATTERNS:
        assert isinstance(label, str) and label
        assert "secret" in pattern.groupindex, label


def test_every_labelled_pattern_redacts_its_own_sample():
    samples = {
        "authorization-bearer": 'curl -H "Authorization: Bearer abc123" http://x',
        "token-header": 'curl -H "X-Folderhost-Token: abc123" http://x',
        "url-credentials": "psql postgres://app:hunter2@db/billing",
        "password-flag": "mysql -u root --password hunter2 billing",
        "short-password-flag": "mysql -u root -p hunter2 billing",
        "secret-flag": "cli --token abc123",
        "key-value": "curl 'http://x/?token=abc123'",
        "env-assignment": "FOO_TOKEN=abc123 make",
    }
    labels = {label for label, _ in SECRET_PATTERNS}
    assert set(samples) == labels, "every pattern needs a sample, and vice versa"
    for label, sample in samples.items():
        assert looks_secret(sample), label


def test_looks_secret_true_for_each_family():
    secrets = (
        'curl -H "Authorization: Bearer abc123" http://x',
        'curl -H "X-Folderhost-Token: abc123" http://x',
        "mysql -u root --password hunter2 billing",
        "mysqldump -u root -p hunter2 billing",
        "cli --api-key=sk-live-9999",
        "curl 'http://x/?client_secret=abc123'",
        "DB_PASSWORD=hunter2 python manage.py migrate",
        "psql postgres://app:hunter2@db/billing",
    )
    for cmd in secrets:
        assert looks_secret(cmd) is True, cmd


def test_looks_secret_false_for_ordinary_text():
    for text in ORDINARY + ("", "echo hello", "ls -la", "git log --oneline -5"):
        assert looks_secret(text) is False, text

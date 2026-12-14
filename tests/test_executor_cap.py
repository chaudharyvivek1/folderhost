"""The output cap, tested without a shell.

The end-to-end version of this lives in test_api and test_security and is
POSIX-only: passing a 200 KB expression through cmd.exe is a different
problem from passing it through /bin/sh, and neither is the cap.
"""
from __future__ import annotations


# --------------------------------------------------------------------------- #
# the output cap, without a shell in the way
# --------------------------------------------------------------------------- #
def test_executor_cap_keeps_both_ends():
    """The cap is head + tail + a marker: a build explains itself at the end."""
    from folderhost.executor import _clip

    data = b"HEAD" + b"A" * 200_000 + b"TAIL"
    text, truncated = _clip(data, 4096)
    assert truncated is True
    assert text.startswith("HEAD")
    assert text.endswith("TAIL")
    assert "bytes dropped" in text
    assert len(text) <= 4096 + 200


def test_executor_cap_leaves_short_output_alone():
    from folderhost.executor import _clip

    text, truncated = _clip(b"small", 4096)
    assert truncated is False and text == "small"

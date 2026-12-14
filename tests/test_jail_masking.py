"""The jail must not hand a command the server's own credential.

A command runs as the same account the server does, so anything that account
can read, a command can read - including `.env`, which holds the token. With
that token a command can call the API on loopback and `/spawn` a process that
is *not* in the jail, which turns a jail into a suggestion.

`_mask_app_dir` puts a tmpfs over the server's directory when bwrap has already
bound a parent of it.
"""
from __future__ import annotations

from pathlib import Path

from folderhost.executor import _mask_app_dir


def test_the_app_directory_is_masked_when_its_parent_is_bound():
    assert _mask_app_dir(["/usr", "/opt"], Path("/opt/folderhost")) == [
        "--tmpfs", "/opt/folderhost"]


def test_a_deeper_app_directory_is_masked_too():
    assert _mask_app_dir(["/usr"], Path("/usr/lib/folderhost")) == [
        "--tmpfs", "/usr/lib/folderhost"]


def test_nothing_is_masked_when_the_app_directory_is_the_bound_path():
    """Hiding the tool would hide the tool."""
    assert _mask_app_dir(["/opt"], Path("/opt")) == []


def test_nothing_is_masked_when_the_app_directory_is_not_bound():
    """It is already invisible; a tmpfs would create it."""
    assert _mask_app_dir(["/usr", "/etc"], Path("/srv/folderhost")) == []


def test_nothing_is_masked_with_no_binds():
    assert _mask_app_dir([], Path("/opt/folderhost")) == []

"""Test harness settings that must not depend on the platform.

The suite asserts exact file contents and exact byte counts in a dozen places.
On Windows, ``Path.write_text`` translates ``\\n`` to ``\\r\\n``, so a fixture that
writes "hello\\n" produces 7 bytes instead of 6 and every one of those
assertions fails for a reason that has nothing to do with the code under test.

Rather than sprinkle ``newline="\\n"`` through 600 tests - where the next test
somebody writes will forget it - the harness makes the default explicit here:
fixture files are written with LF on every platform. The API itself is unchanged
and still returns exactly the bytes that are on disk.
"""

from __future__ import annotations

import pathlib

_real_write_text = pathlib.Path.write_text


def _write_text_lf(self, data, encoding=None, errors=None, newline=None):
    return _real_write_text(self, data, encoding=encoding, errors=errors,
                            newline="\n" if newline is None else newline)


pathlib.Path.write_text = _write_text_lf

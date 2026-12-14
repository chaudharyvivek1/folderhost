"""folderhost - a token-protected terminal and file API for exactly one folder."""

from __future__ import annotations

from .config import VERSION, Config, ConfigError, generate_token, load_config

__all__ = ["create_app", "Config", "ConfigError", "VERSION", "generate_token", "load_config"]
__version__ = VERSION


def __getattr__(name: str):
    """Import the app lazily.

    ``folderhost.mcp_tools`` is standard library only, and the stdio MCP bridge
    imports it without FastAPI installed.  Pulling ``api`` in at package import
    time would break that, so ``create_app`` resolves on first use instead.
    """
    if name == "create_app":
        from .api import create_app
        return create_app
    raise AttributeError(name)

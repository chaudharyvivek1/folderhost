"""folderhost - a token-protected terminal and file API for exactly one folder."""

from .api import create_app
from .config import VERSION, Config, ConfigError, generate_token, load_config

__all__ = ["create_app", "Config", "ConfigError", "VERSION", "generate_token", "load_config"]
__version__ = VERSION

"""Documented BB CLI integration primitives."""

from .bb_cli import BBCLI, BBCLIError, BBTimeout, BBProtocolError, ProviderUnavailable

__all__ = ["BBCLI", "BBCLIError", "BBTimeout", "BBProtocolError", "ProviderUnavailable"]

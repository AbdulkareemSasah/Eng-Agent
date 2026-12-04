"""The generic MCP adapter: one port serving every non-CSI server through a reviewed profile (spec 0022)."""

from eng_harness.adapters.generic_mcp._profile import (
    GenericProfile,
    GenericProfileError,
    ProfileBuild,
    ProfileTool,
    check_profile_schemas,
    load_profile,
)

__all__ = [
    "GenericProfile",
    "GenericProfileError",
    "ProfileBuild",
    "ProfileTool",
    "check_profile_schemas",
    "load_profile",
]

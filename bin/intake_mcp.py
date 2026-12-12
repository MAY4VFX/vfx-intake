#!/usr/bin/env python3
"""Path-compatible entry for the intake MCP server (stdio): the code lives in vfx_intake/intake_mcp.py.

Hermes tenants start `python3 <repo>/bin/intake_mcp.py`; installed packages use the `vfx-intake-mcp` command instead.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from vfx_intake import intake_mcp as _intake_mcp  # noqa: E402

if __name__ == "__main__":
    _intake_mcp.main()
else:
    sys.modules[__name__] = _intake_mcp

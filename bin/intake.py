#!/usr/bin/env python3
"""Path-compatible entry for the intake CLI: the code lives in vfx_intake/intake.py.

Hermes tenants run `python3 <repo>/bin/intake.py …` and scripts do `import intake` with bin/ on sys.path; both keep
working. On import this shim hands over the real module itself (sys.modules swap), so `intake.JOURNAL` and friends are
the package's own globals, not copies.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from vfx_intake import intake as _intake  # noqa: E402

if __name__ == "__main__":
    sys.exit(_intake.main())
sys.modules[__name__] = _intake

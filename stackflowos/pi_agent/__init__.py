"""pi agent integration: an operator-owned pi session per project workspace.

Phase 1 exposes the control plane (processes, commands, audit events).  The
WebUI screen and the approval bridge are later phases; see
``docs/team/pi.md`` for the contract and the security posture.
"""

from .api import PiExtension, build
from .bridge import translate
from .runtime import PiProcess, PiRuntime

__all__ = ["PiExtension", "PiProcess", "PiRuntime", "build", "translate"]

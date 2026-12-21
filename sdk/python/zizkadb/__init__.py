from .client import ZizkaDB
from .context import LineageContext
from .instrumentation import Instrumentation, instrument
from .models import ImpactNode, ImpactTree
from .exceptions import (
    ZizkaDBError, AuthError, NotFoundError, RateLimitError, AgentScopeError, AgentSuspendedError,
)

try:
    from importlib.metadata import version as _pkg_version

    __version__ = _pkg_version("zizkadb-sdk")
except Exception:
    __version__ = "1.0.0"

__all__ = [
    "ZizkaDB",
    "LineageContext",
    "ImpactNode",
    "ImpactTree",
    "instrument",
    "Instrumentation",
    "ZizkaDBError",
    "AuthError",
    "NotFoundError",
    "RateLimitError",
    "AgentScopeError",
    "AgentSuspendedError",
    "__version__",
]

"""Ledgit: a git-backed, versioned JSON/CSV database."""

from .store import Ledger, LedgitError, NotFoundError, ValidationError

__version__ = "0.1.0"
__all__ = ["Ledger", "LedgitError", "NotFoundError", "ValidationError", "__version__"]

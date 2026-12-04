"""M12 -- the contract's validator. Since M13 it lives in core/schema.py (the
settings loader needs it at run time); this module re-exports it so every
M12 import keeps working."""
from core.schema import HERE, TYPES, Invalid, check, load, validate  # noqa: F401

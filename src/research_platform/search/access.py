"""Service-layer policy for private inspection and public passage rights."""

from __future__ import annotations

from enum import Enum


class EvidenceAccessProfile(str, Enum):
    """Server-selected evidence access profile; never selected by a request."""

    DISABLED = "disabled"
    TRUSTED_PRIVATE_LOCAL = "trusted_private_local"

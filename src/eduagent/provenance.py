"""Strict checks for source and artifact references in a material envelope."""
from __future__ import annotations

from collections.abc import Mapping, Set
from typing import Any


def reference_belongs_to_material(
    source_id: str | None,
    artifact_id: str | None,
    root_source_ids: Set[str],
    artifacts: Mapping[str, Mapping[str, Any]],
) -> bool:
    """Accept root sources or artifacts whose declared root is in the material.

    Nested media extractors assign their own source IDs to derived artifacts.
    Such IDs are valid citations only when the exact artifact owns that source ID
    and its root_id points to one of this material's source files.
    """
    if not source_id:
        return False
    if artifact_id is None:
        return source_id in root_source_ids
    artifact = artifacts.get(artifact_id)
    if artifact is None or artifact.get("source_id") != source_id:
        return False
    root_id = artifact.get("root_id") or artifact.get("source_id")
    return root_id in root_source_ids

"""DAO 层入口：由按职责拆分的 Store*Mixin 组合而成，对外保持兼容。"""

from __future__ import annotations

from .store_agentic import StoreAgenticMixin
from .store_archive import StoreArchiveMixin
from .store_base import (
    KW_OVERFETCH,
    FactWrite,
    NoEvidenceError,
    StoreBaseMixin,
    StoreError,
    _BULK_EVENT_SQL,
    _CREATE_FTS_TRIGGERS,
    _FTS_TRIGGERS,
    _dedupe_tokens,
    _now,
    _one_edit,
    _split_tokens,
    fact_keys,
)
from .store_consolidate import StoreConsolidateMixin
from .store_entities import StoreEntitiesMixin
from .store_events import StoreEventsMixin
from .store_facts import StoreFactsMixin
from .store_pin_links import StorePinLinksMixin
from .store_search import StoreSearchMixin
from .store_sessions import StoreSessionsMixin
from .store_stats import StoreStatsMixin


class Store(
    StoreEventsMixin,
    StorePinLinksMixin,
    StoreSearchMixin,
    StoreArchiveMixin,
    StoreEntitiesMixin,
    StoreFactsMixin,
    StoreAgenticMixin,
    StoreSessionsMixin,
    StoreStatsMixin,
    StoreConsolidateMixin,
    StoreBaseMixin,
):
    """Unified SQLite WAL memory store."""


__all__ = [
    "KW_OVERFETCH",
    "FactWrite",
    "NoEvidenceError",
    "Store",
    "StoreError",
    "fact_keys",
]

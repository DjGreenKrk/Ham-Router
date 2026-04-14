from __future__ import annotations

import time
from collections import OrderedDict


class DedupCache:
    def __init__(self, max_items: int = 2000, ttl_seconds: int = 60) -> None:
        self.max_items = max_items
        self.ttl_seconds = ttl_seconds
        self._store: OrderedDict[str, float] = OrderedDict()

    def _prune(self) -> None:
        now = time.time()
        expired = [key for key, ts in self._store.items() if now - ts > self.ttl_seconds]
        for key in expired:
            self._store.pop(key, None)
        while len(self._store) > self.max_items:
            self._store.popitem(last=False)

    def seen(self, key: str) -> bool:
        self._prune()
        return key in self._store

    def add(self, key: str) -> None:
        self._store[key] = time.time()
        self._store.move_to_end(key)
        self._prune()

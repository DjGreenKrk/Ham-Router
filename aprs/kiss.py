from __future__ import annotations

import logging
from dataclasses import dataclass

from core.model import PositionEvent, Source


@dataclass(slots=True)
class KISSConfig:
    host: str = "127.0.0.1"
    port: int = 8001


class KISSAdapter:
    source_name = Source.APRS

    def __init__(self, config: KISSConfig) -> None:
        self.config = config
        self.log = logging.getLogger("kiss")

    async def connect(self) -> None:
        self.log.info("KISS adapter stub for %s:%s", self.config.host, self.config.port)

    async def send(self, event: PositionEvent) -> None:
        self.log.info("KISS stub send for event %s", event.id)

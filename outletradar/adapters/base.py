from __future__ import annotations

from typing import Iterator

REGISTRY: dict[str, type["Adapter"]] = {}


def register(kind: str):
    def deco(cls):
        REGISTRY[kind] = cls
        cls.kind = kind
        return cls
    return deco


class Adapter:
    kind = "base"

    def __init__(self, cfg: dict, fetcher):
        self.cfg = cfg
        self.fetcher = fetcher

    def rotate(self, urls: list[str]) -> list[str]:
        """Start where the previous (time-limited) run stopped, so every product is revisited."""
        self.attempted = 0
        if not urls:
            return urls
        c = int(self.cfg.get("_cursor", 0)) % len(urls)
        self.total = len(urls)
        return urls[c:] + urls[:c]

    def records(self) -> Iterator[dict]:  # pragma: no cover - interface
        raise NotImplementedError

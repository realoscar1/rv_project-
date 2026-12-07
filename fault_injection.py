"""Deterministic fault injection for the JSON/TCP laboratory simulator.

This can suppress complete application messages before transmission.
It does not model actual wireless packet error rates, TLS, or ETSI ITS-G5.
"""
from __future__ import annotations
from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass
class DropOnce:
    sender: Callable[[str, int, dict[str, Any]], None]
    types: set[str]
    sender_ids: set[str] | None = None
    dropped: list[str] = field(default_factory=list)
    dropped_types: set[str] = field(default_factory=set)

    def __call__(self, host: str, port: int, message: dict[str, Any]) -> None:
        kind = message['type']
        if (kind in self.types and kind not in self.dropped_types
                and (self.sender_ids is None or message['sender_id'] in self.sender_ids)):
            self.dropped_types.add(kind)
            self.dropped.append(message['message_id'])
            raise OSError(f'SIMULATED_DROP:{kind}')
        self.sender(host, port, message)

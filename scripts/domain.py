"""Repository-owned data shapes shared by providers, transports and the CLI."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class FlightRow:
    source: str
    price: float | None
    currency: str | None = None
    airlines: str | None = None
    stops: int | None = None
    depart: str | None = None
    arrive: str | None = None
    dur_min: int | None = None
    flight_numbers: list[str] = field(default_factory=list)
    book_url: str | None = None
    direct: bool | None = None
    self_transfer: bool | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {**self.raw, **{k: v for k, v in self.__dict__.items() if k != "raw"}}


@dataclass
class HotelRow:
    source: str
    name: str
    price: float | None
    currency: str | None = None
    score: float | None = None
    km: float | None = None
    url: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {**self.raw, **{k: v for k, v in self.__dict__.items() if k != "raw"}}

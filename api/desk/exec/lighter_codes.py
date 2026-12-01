from dataclasses import dataclass

from desk.config import LighterCodesFile, LighterOutcome


@dataclass(frozen=True)
class VenueOutcome:
    kind: LighterOutcome
    reason: str


def classify(table: LighterCodesFile, http_status: int, code: int | None) -> VenueOutcome:
    if http_status in table.throttled_http:
        return VenueOutcome("rate_limited", f"http_{http_status}")
    if code is None:
        return VenueOutcome("unknown", f"http_{http_status}")
    if code == table.ok_code and http_status == table.ok_code:
        return VenueOutcome("accepted", "")
    entry = table.codes.get(code)
    if entry is None:
        return VenueOutcome(table.unlisted, f"lighter_{code}")
    return VenueOutcome(entry.outcome, entry.reason)

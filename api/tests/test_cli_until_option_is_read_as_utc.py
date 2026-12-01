import pytest
from lighter_fake import utc

from desk.cli import _parse_until


@pytest.mark.parametrize(
    "value",
    ["2026-11-20T12:00:00Z", "2026-11-20T12:00:00+00:00", "2026-11-20T17:30:00+05:30", "2026-11-20T12:00:00"],
)
def test_until_with_or_without_an_offset_means_the_same_instant_in_utc(value: str) -> None:
    assert _parse_until(value) == utc(2026, 11, 20, 12)


def test_no_until_means_the_default_last_closed_hour() -> None:
    assert _parse_until(None) is None

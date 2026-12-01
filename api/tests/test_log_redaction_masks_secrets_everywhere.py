from desk.obs import MASK, redactor


def test_secret_is_masked_in_nested_values() -> None:
    scrub = redactor(["s3cret-key-value"])
    event = {
        "event": "call failed s3cret-key-value",
        "headers": {"authorization": "Bearer s3cret-key-value"},
        "args": ["x", "s3cret-key-value"],
        "n": 5,
    }
    out = scrub(None, "info", event)
    assert out == {
        "event": f"call failed {MASK}",
        "headers": {"authorization": f"Bearer {MASK}"},
        "args": ["x", MASK],
        "n": 5,
    }


def test_longer_secret_wins_over_its_prefix() -> None:
    scrub = redactor(["abcdefgh", "abcdefgh-longer"])
    assert scrub(None, "info", {"event": "abcdefgh-longer"}) == {"event": MASK}


def test_no_secrets_leaves_event_alone() -> None:
    event = {"event": "hello", "n": 1}
    assert redactor([])(None, "info", dict(event)) == event

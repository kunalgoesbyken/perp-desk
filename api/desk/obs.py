import logging
import sys
from collections.abc import Callable, Iterable

import structlog

MASK = "***"


def scrubber(secrets: Iterable[str]) -> Callable[[object], object]:
    values = sorted({s for s in secrets if s}, key=len, reverse=True)

    def scrub(value: object) -> object:
        if isinstance(value, str):
            for secret in values:
                value = value.replace(secret, MASK)
            return value
        if isinstance(value, dict):
            return {k: scrub(v) for k, v in value.items()}
        if isinstance(value, list | tuple):
            return type(value)(scrub(v) for v in value)
        return value

    return scrub


def redactor(secrets: Iterable[str]) -> Callable:
    scrub = scrubber(secrets)

    def processor(_logger: object, _name: str, event: dict) -> dict:
        return scrub(event)

    return processor


def configure(*, json: bool, level: str, secrets: Iterable[str], network: str) -> None:
    logging.basicConfig(format="%(message)s", stream=sys.stdout, level=level)
    renderer = structlog.processors.JSONRenderer() if json else structlog.dev.ConsoleRenderer()
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.format_exc_info,
            redactor(secrets),
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.getLevelName(level)),
        cache_logger_on_first_use=True,
    )
    structlog.contextvars.bind_contextvars(network=network)

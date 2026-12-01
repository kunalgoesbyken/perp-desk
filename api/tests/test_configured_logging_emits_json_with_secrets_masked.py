import json

import structlog

from desk.obs import MASK, configure


def test_json_logs_carry_the_network_and_hide_secrets(capsys) -> None:
    structlog.reset_defaults()
    configure(json=True, level="INFO", secrets=["hunter2-secret"], network="testnet")
    structlog.get_logger().info("login", detail="password hunter2-secret used")
    structlog.reset_defaults()
    line = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert line["network"] == "testnet"
    assert line["detail"] == f"password {MASK} used"
    assert "hunter2-secret" not in json.dumps(line)


def test_debug_lines_are_dropped_at_info_level(capsys) -> None:
    structlog.reset_defaults()
    configure(json=True, level="INFO", secrets=[], network="paper")
    structlog.get_logger().debug("noisy")
    structlog.reset_defaults()
    assert "noisy" not in capsys.readouterr().out

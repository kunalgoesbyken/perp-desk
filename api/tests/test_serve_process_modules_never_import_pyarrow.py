import subprocess
import sys

SERVE_MODULES = [
    "desk.cli",
    "desk.data.asof",
    "desk.data.backfill",
    "desk.data.lighter_rest",
    "desk.data.lighter_ws",
    "desk.data.news",
    "desk.data.oi_archive",
    "desk.data.quality",
    "desk.data.ratelimit",
    "desk.data.recorder",
    "desk.data.retention",
]


def test_importing_every_data_module_leaves_pyarrow_unloaded() -> None:
    code = (
        "import importlib, sys\n"
        f"for name in {SERVE_MODULES!r}:\n"
        "    importlib.import_module(name)\n"
        "assert 'pyarrow' not in sys.modules, 'pyarrow was imported'\n"
    )
    done = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr

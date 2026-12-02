import importlib.util
from pathlib import Path

APP = Path(__file__).parents[1] / "notebooks" / "app.py"


def test_app_runs_on_the_sample_and_finds_every_planted_break() -> None:
    spec = importlib.util.spec_from_file_location("reconciliation_app", APP)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    _, defs = module.app.run()

    headline = defs["card"].headline.row(0, named=True)
    assert headline["open_issues"] == 21
    assert defs["audit"].height == 754
    assert defs["warnings"] == []

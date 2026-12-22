"""Live tests spend the Claude subscription, so they run only when `-m live` is given."""

from pathlib import Path

import pytest


def pytest_collection_modifyitems(config, items):
    if "live" in config.option.markexpr:
        return
    skip = pytest.mark.skip(reason="uses the Claude subscription; run with -m live")
    for item in items:
        if Path(__file__).parent in item.path.parents:
            item.add_marker(skip)

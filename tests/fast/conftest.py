import pytest


@pytest.fixture
def store(tmp_path):
    from evalcore.store import Store

    return Store(tmp_path / "data")

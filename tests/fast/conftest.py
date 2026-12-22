import pytest
from sample_folder import sample  # noqa: F401 (a fixture)


@pytest.fixture
def store(tmp_path):
    from evalcore.store import Store

    return Store(tmp_path / "data")

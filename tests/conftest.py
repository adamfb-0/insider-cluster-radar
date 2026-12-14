from pathlib import Path

import pytest

from radar import store
from radar.config import load_config

FIXTURES = Path(__file__).parent / "fixtures"


def fixture_bytes(prefix: str) -> bytes:
    (path,) = FIXTURES.glob(f"{prefix}__*.txt")
    return path.read_bytes()


@pytest.fixture
def cfg():
    return load_config()


@pytest.fixture
def conn():
    c = store.connect(":memory:")
    yield c
    c.close()

import pytest

from pantry_chef import db, loader


@pytest.fixture(scope="session")
def store_path(tmp_path_factory):
    """A fresh Relate store built from data/source, so tests never touch data/pantry.rl."""
    path = tmp_path_factory.mktemp("relate") / "test.rl"
    conn = db.connect(path)
    loader.load(conn)
    conn.close() if hasattr(conn, "close") else None
    return path


@pytest.fixture()
def conn(store_path):
    c = db.connect(store_path)
    yield c
    if hasattr(c, "close"):
        c.close()

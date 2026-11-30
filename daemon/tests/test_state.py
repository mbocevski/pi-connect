import sys
from pathlib import Path

import pytest

from pi_connect.state import STATE_FILE, State, state_dir


def test_state_dir_follows_the_environment(monkeypatch):
    assert state_dir({"PI_CONNECT_STATE_DIR": "/s"}) == Path("/s")
    monkeypatch.setattr(sys, "platform", "linux")
    assert state_dir({"XDG_STATE_HOME": "/x"}) == Path("/x/pi-connect")
    assert state_dir({}) == Path.home() / ".local" / "state" / "pi-connect"
    monkeypatch.setattr(sys, "platform", "darwin")
    assert state_dir({}) == Path.home() / "Library" / "Application Support" / "pi-connect"


def test_a_missing_file_is_a_fresh_state(tmp_path: Path):
    assert State.load(tmp_path) == State()


def test_state_survives_a_round_trip_and_ignores_unknown_keys(tmp_path: Path):
    state = State(
        relay="wss://r", machine="devbox", fleet="f", hosts={"g": {"identity": "i", "name": "box"}}
    )
    state.save(tmp_path / "new")
    assert State.load(tmp_path / "new") == state
    assert (tmp_path / "new").stat().st_mode & 0o777 == 0o700
    raw = (tmp_path / "new" / STATE_FILE).read_text().replace('"relay"', '"future": 1, "relay"')
    (tmp_path / "new" / STATE_FILE).write_text(raw)
    assert State.load(tmp_path / "new") == state
    assert state.public()["machine"] == "devbox"


@pytest.mark.parametrize("name", [".state.json.tmp"])
def test_saving_leaves_no_temporary_file(tmp_path: Path, name: str):
    State().save(tmp_path)
    assert not (tmp_path / name).exists()

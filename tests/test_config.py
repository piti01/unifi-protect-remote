import stat
from pathlib import Path

import pytest

from protect_remote import config
from protect_remote.config import Cameras, ConfigError

INSTANCE = {"name": "My Home", "host": "192.168.1.1", "username": "u", "password": "p"}


def test_missing_and_empty_file_mean_setup(tmp_path):
    file = tmp_path / "config.yaml"
    assert config.load(file).needs_setup
    file.write_text("")
    assert config.load(file).needs_setup


def test_round_trip_keeps_values_and_is_private(tmp_path):
    file = tmp_path / "new" / "config.yaml"
    cfg = config.parse({"storage": "/backup", "instances": [INSTANCE | {"alerts": {"to": ["a@b.c"]}}]})
    config.save(file, cfg)
    assert config.load(file) == cfg
    assert not cfg.needs_setup
    assert cfg.instances[0].id == "my-home"
    assert stat.S_IMODE(file.stat().st_mode) == 0o600
    assert [p.name for p in file.parent.iterdir()] == ["config.yaml"]


def test_all_alerts_are_on_for_older_files():
    old = config.parse({"instances": [INSTANCE | {"alerts": {"to": ["a@b.c"], "no_video_hours": 0}}]}).instances[0]
    assert old.alerts.send == config.ALERT_KINDS
    assert (old.alerts.no_video_hours, old.alerts.low_space_percent) == (0, 10)


def test_broken_file_is_reported_and_kept(tmp_path):
    file = tmp_path / "config.yaml"
    file.write_text("instances: [")
    with pytest.raises(ConfigError, match="not valid YAML"):
        config.load(file)
    assert file.read_text() == "instances: ["


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"hots": "x"}, "unknown setting hots"),
        ({"host": "https://nvr"}, "host must be"),
        ({"host": ""}, "host must be"),
        ({"password": ""}, "password"),
        ({"events": ["montion"]}, "unknown events montion"),
        ({"camera_events": {"cam1": ["montion"]}}, "unknown events montion"),
        ({"camera_events": {"cam1": "motion"}}, "expected a list for each camera"),
        ({"cameras": {"mode": "all"}}, "cameras.mode"),
        ({"retention_days": -1}, "0 or more"),
        ({"retention_days": "30"}, "expected a number"),
        ({"enabled": "no"}, "true or false"),
        ({"alerts": {"to": ["a@b.c\nBcc: x@y.z"]}}, "invalid e-mail"),
        ({"alerts": {"send": ["ofline"]}}, "unknown alerts ofline"),
        ({"fingerprint": "abc"}, "SHA-256"),
        ({"tls": "maybe"}, "tls must be"),
        ({"port": 0}, "invalid port"),
        ({"storage": "videos"}, "storage must be an absolute path"),
    ],
)
def test_mistakes_are_named(change, message):
    with pytest.raises(ConfigError, match=message):
        config.parse({"instances": [INSTANCE | change]})


def test_names_must_be_unique():
    with pytest.raises(ConfigError, match="unique"):
        config.parse({"instances": [INSTANCE, INSTANCE]})


def test_there_is_always_one_favorite():
    home, office = INSTANCE | {"name": "Home"}, INSTANCE | {"name": "Office"}
    assert config.parse({}).favorite == ""
    assert config.parse({"instances": [home, office]}).favorite == "home"
    assert config.parse({"instances": [home, office], "favorite": "office"}).favorite == "office"
    assert config.parse({"instances": [home], "favorite": "office"}).favorite == "home"


def test_folder_names_stay_readable():
    assert config.slug("Büro Süd / Straße") == "buero-sued-strasse"
    assert config.slug("Bu\u0308ro") == "buero"  # as macOS writes it
    assert config.slug("Café 1") == "cafe-1"
    assert config.slug("b-ro") == "b-ro"  # ids that were saved before stay as they are


def test_camera_selection():
    assert Cameras("exclude", ["a"]).wants("new")
    assert not Cameras("exclude", ["a"]).wants("a")
    assert Cameras("include", ["a"]).wants("a")
    assert not Cameras("include", ["a"]).wants("new")


def test_example_file_is_valid():
    cfg = config.load(Path(__file__).parent.parent / "config.example.yaml")
    default = config.Instance()
    for name in ("cameras", "events", "backfill_days", "retention_days", "poll_seconds", "pause_seconds", "max_mbit",
                 "parallel_downloads", "camera_events", "skip_motion", "skip_motion_seconds"):  # fmt: skip
        assert getattr(cfg.instances[0], name) == getattr(default, name), name

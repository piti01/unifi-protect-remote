"""Loading, validating and saving the YAML configuration file."""

from __future__ import annotations

import os
import re
import tempfile
import unicodedata
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any

import yaml

# What a user can choose to back up. "audio" covers every sound alarm, "continuous" is 24/7 footage.
EVENT_KINDS = [
    "motion", "person", "vehicle", "animal", "package", "licensePlate", "face", "audio", "ring", "continuous",
]  # fmt: skip
DEFAULT_KINDS = [k for k in EVENT_KINDS if k != "continuous"]
ALERT_KINDS = ["offline", "no_video", "low_space", "storage"]
LANGUAGES = ["en", "de"]


class ConfigError(ValueError):
    """The configuration is invalid; the message is meant for the user."""


@dataclass
class Smtp:
    host: str = ""
    port: int = 587
    security: str = "starttls"  # starttls | tls | none
    username: str = ""
    password: str = ""
    sender: str = ""


@dataclass
class Cameras:
    mode: str = "exclude"  # exclude: all but `ids` (new cameras join automatically) | include: only `ids`
    ids: list[str] = field(default_factory=list)

    def wants(self, camera_id: str) -> bool:
        return (camera_id in self.ids) == (self.mode == "include")


@dataclass
class Alerts:
    to: list[str] = field(default_factory=list)
    send: list[str] = field(default_factory=lambda: list(ALERT_KINDS))  # the others only show up in the status
    no_video_hours: float = 24  # 0 disables
    offline_minutes: float = 15  # 0 disables
    low_space_percent: float = 10  # 0 disables


@dataclass
class Instance:
    id: str = ""
    name: str = ""
    enabled: bool = True
    storage: str = ""  # folder of this console, empty means the one for all
    host: str = ""
    port: int = 443
    username: str = ""
    password: str = ""
    tls: str = "pin"  # pin: only the certificate in `fingerprint` | verify: public authority | skip: no check
    fingerprint: str = ""  # SHA-256 of the console's certificate
    cameras: Cameras = field(default_factory=Cameras)
    events: list[str] = field(default_factory=lambda: list(DEFAULT_KINDS))
    camera_events: dict[str, list[str]] = field(default_factory=dict)  # camera id -> replaces `events`
    skip_motion: bool = False  # no motion clip if a detection on the same camera starts at about the same time
    skip_motion_seconds: float = 3  # how far apart the two may start
    backfill_days: float = 7
    retention_days: float = 30  # 0 keeps everything
    poll_seconds: int = 120
    pause_seconds: float = 2
    parallel_downloads: int = 2
    max_mbit: float = 100  # for all downloads of this console together, 0 is unlimited
    alerts: Alerts = field(default_factory=Alerts)

    def events_of(self, camera_id: str) -> list[str]:
        return self.camera_events.get(camera_id, self.events)

    @property
    def connection(self) -> tuple:
        """Everything that decides whether we get through to the console."""
        return self.host, self.port, self.username, self.password, self.tls, self.fingerprint


@dataclass
class Config:
    host: str = "0.0.0.0"  # noqa: S104 - it is a server
    port: int = 8080
    storage: str = ""
    language: str = "en"  # of e-mails; the web interface follows the browser
    zip_max_gb: float = 1  # largest ZIP file to download, 0 is unlimited
    smtp: Smtp = field(default_factory=Smtp)
    favorite: str = ""  # id of the console that the web interface shows first
    instances: list[Instance] = field(default_factory=list)

    @property
    def needs_setup(self) -> bool:
        return not self.storage


UMLAUTS = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})


def slug(text: str) -> str:
    """Name of a folder, readable on every file system."""
    plain = unicodedata.normalize("NFC", text).lower().translate(UMLAUTS)
    plain = unicodedata.normalize("NFKD", plain).encode("ascii", "ignore").decode()  # é becomes e
    return re.sub(r"[^a-z0-9]+", "-", plain).strip("-")


def _build(cls: type, data: Any, where: str) -> Any:
    """Build dataclass `cls` from a plain dict, checking keys and scalar types."""
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ConfigError(f"{where}: expected a mapping")
    defaults = cls()
    known = {f.name for f in fields(cls)}
    if unknown := set(data) - known:
        raise ConfigError(f"{where}: unknown setting {', '.join(sorted(map(str, unknown)))}")
    values: dict[str, Any] = {}
    for key, value in data.items():
        default, path = getattr(defaults, key), f"{where}.{key}"
        if value is None:
            continue
        if key == "instances":
            if not isinstance(value, list):
                raise ConfigError(f"{path}: expected a list")
            value = [_build(Instance, v, f"instances[{i}]") for i, v in enumerate(value)]
        elif hasattr(default, "__dataclass_fields__"):
            value = _build(type(default), value, path)
        elif isinstance(default, list):
            if not isinstance(value, list):
                raise ConfigError(f"{path}: expected a list")
            value = [str(v).strip() for v in value if str(v).strip()]
        elif isinstance(default, dict):
            if not isinstance(value, dict) or not all(isinstance(v, list) for v in value.values()):
                raise ConfigError(f"{path}: expected a list for each camera")
            value = {str(k): [str(v) for v in kinds] for k, kinds in value.items()}
        elif isinstance(default, bool):
            if not isinstance(value, bool):
                raise ConfigError(f"{path}: expected true or false")
        elif isinstance(default, int | float):
            if isinstance(value, bool) or not isinstance(value, int | float) or not 0 <= value < 1e9:
                raise ConfigError(f"{path}: expected a number of 0 or more")
        else:
            value = str(value) if key == "password" else str(value).strip()
        values[key] = value
    return cls(**values)


def parse(data: Any) -> Config:
    """Turn plain data (from YAML or the web UI) into a validated Config."""
    cfg = _build(Config, data, "config")
    if cfg.storage and not Path(cfg.storage).is_absolute():
        raise ConfigError("storage: must be an absolute path")
    if cfg.language not in LANGUAGES:
        raise ConfigError("language: must be en or de")
    if cfg.smtp.security not in ("starttls", "tls", "none"):
        raise ConfigError("smtp.security: must be starttls, tls or none")
    seen: set[str] = set()
    for inst in cfg.instances:
        inst.name = inst.name or inst.host
        inst.id = slug(inst.id or inst.name)
        label = f"instance {inst.name or '?'}"
        if not inst.id or inst.id in seen:
            raise ConfigError(f"{label}: needs a unique name")
        seen.add(inst.id)
        if inst.storage and not Path(inst.storage).is_absolute():
            raise ConfigError(f"{label}: storage must be an absolute path")
        if not re.fullmatch(r"[A-Za-z0-9.-]+|[0-9A-Fa-f:]+", inst.host):
            raise ConfigError(f"{label}: host must be a host name or IP address, without https://")
        if not (inst.username and inst.password):
            raise ConfigError(f"{label}: username and password are required")
        if not 1 <= inst.port <= 65535:
            raise ConfigError(f"{label}: invalid port")
        if inst.tls not in ("pin", "verify", "skip"):
            raise ConfigError(f"{label}: tls must be pin, verify or skip")
        inst.fingerprint = inst.fingerprint.replace(":", "").lower()
        if not re.fullmatch(r"([0-9a-f]{64})?", inst.fingerprint):
            raise ConfigError(f"{label}: fingerprint must be a SHA-256 hash")
        if inst.cameras.mode not in ("exclude", "include"):
            raise ConfigError(f"{label}: cameras.mode must be exclude or include")
        if bad := set(inst.events).union(*inst.camera_events.values()) - set(EVENT_KINDS):
            raise ConfigError(f"{label}: unknown events {', '.join(sorted(bad))}")
        if any("@" not in a or re.search(r"[\s,<>]", a) for a in inst.alerts.to):
            raise ConfigError(f"{label}: alerts.to contains an invalid e-mail address")
        if bad := set(inst.alerts.send) - set(ALERT_KINDS):
            raise ConfigError(f"{label}: unknown alerts {', '.join(sorted(bad))}")
        inst.alerts.low_space_percent = min(100, inst.alerts.low_space_percent)
        # A long time would drop motion that has nothing to do with the detection.
        inst.skip_motion_seconds = min(60, inst.skip_motion_seconds)
        # Protects the console from a typo such as poll_seconds: 0.
        inst.poll_seconds = max(15, int(inst.poll_seconds))
        inst.parallel_downloads = min(16, max(1, int(inst.parallel_downloads)))
    # There is always exactly one favorite. The first console becomes it and stays it when others are added.
    cfg.favorite = slug(cfg.favorite)
    if cfg.favorite not in seen:
        cfg.favorite = cfg.instances[0].id if cfg.instances else ""
    return cfg


def load(path: Path) -> Config:
    """Read the file. Missing or empty means defaults; a broken file is an error, never overwritten."""
    try:
        text = path.read_text("utf-8")
    except FileNotFoundError:
        return Config()
    try:
        return parse(yaml.safe_load(text))
    except yaml.YAMLError as err:
        raise ConfigError(f"{path} is not valid YAML: {err}") from err


def save(path: Path, cfg: Config) -> None:
    """Write atomically and readable by the owner only, because it holds passwords."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".config-")  # created with mode 0600
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("# UniFi Protect Remote. Edit here or in the web interface (which drops comments).\n")
            yaml.safe_dump(asdict(cfg), f, sort_keys=False, allow_unicode=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise

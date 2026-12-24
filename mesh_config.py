"""Private configuration shared by the manual tool, packager and controller."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from urllib.parse import urlsplit


class MeshError(Exception):
    pass


def require(ok, message):
    if not ok:
        raise MeshError(message)


def valid_name(name):
    require(isinstance(name, str) and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", name)
            and name != "local",
            "Use a short lowercase name with letters, digits, '-' or '_' (not local).")
    return name


def default_dir():
    return Path.home() / ".orca-mesh"


def expand(value):
    return Path(os.path.expandvars(str(value))).expanduser().resolve()


def location(override=None):
    path = expand(override or os.getenv("ORCA_MESH_CONFIG") or default_dir() / "mesh.conf")
    require(path.suffix.lower() == ".conf", "Choose a private .conf file.")
    return path


def unique(pairs):
    data = {}
    for key, value in pairs:
        require(key not in data, "Duplicate key in configuration.")
        data[key] = value
    return data


def read(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique)
    except (OSError, ValueError):
        raise MeshError("Cannot read configuration. Check the file, UTF-8 encoding and JSON syntax.") from None
    require(isinstance(data, dict), "Expected a JSON object.")
    return data


def new(name):
    return {"version": 1, "self": valid_name(name), "registrars": [], "report_port": 47833,
            "paths": {key: "" for key in ("orca", "tailscale", "pythonw", "staging")},
            "members": {}}


def validate(cfg, *, ready=False):
    require(isinstance(cfg, dict) and set(cfg) <=
            {"version", "self", "registrars", "report_port", "paths", "members"},
            "Unknown configuration field. Use mesh.conf.example as a guide.")
    require(type(cfg.get("version", 1)) is int and cfg.get("version", 1) == 1,
            "Unsupported configuration version.")
    name = valid_name(cfg.get("self"))
    port = cfg.get("report_port", 47833)
    require(type(port) is int and 1 <= port <= 65535, "Invalid report_port.")
    paths = cfg.get("paths", {})
    require(isinstance(paths, dict) and set(paths) <= {"orca","tailscale","pythonw","staging"},
            "Unknown paths entry.")
    for value in paths.values():
        require(isinstance(value, str) and "\x00" not in value and "://" not in value,
                "Use local paths, never URLs or pairing links.")
    members = cfg.get("members")
    require(isinstance(members, dict), "Expected a members object.")
    for alias, pin in members.items():
        valid_name(alias)
        require(isinstance(pin, dict) and set(pin) == {"installation", "tailnet_id"} and
                all(isinstance(v, str) and re.fullmatch(r"[a-zA-Z0-9_.:-]{1,180}", v)
                    for v in pin.values()), "Invalid or incomplete device identity.")
    for key in ("installation", "tailnet_id"):
        require(len({pin[key] for pin in members.values()}) == len(members), "Duplicate machine ID.")
    registrars = cfg.get("registrars", [])
    require(isinstance(registrars, list), "registrars must be an array.")
    for alias in registrars:
        valid_name(alias)
    require(name not in registrars and len(set(registrars)) == len(registrars),
            "List each remote registrar once. The controller is already included.")
    if ready or members:
        require(name in members and set(registrars) <= set(members),
                "Pin the controller and all listed registrars before packaging.")
    return cfg


def path_setting(cfg, key, config_path, fallback=None):
    raw = cfg.get("paths", {}).get(key)
    if not raw:
        return fallback
    value = Path(os.path.expandvars(raw)).expanduser()
    return str((config_path.parent / value).resolve() if not value.is_absolute() else value.resolve())


def write(path, data, *, create_only=False):
    """Never truncate a live roster. Restrict new files to the current user on POSIX."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    if create_only:
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            raise MeshError("Config already exists. Choose a new --config path.") from None
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
        return
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent,
                                     delete=False, prefix=".mesh-", suffix=".tmp") as f:
        f.write(payload)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


def legacy_roster():
    return default_dir() / "members.json"


def legacy_desktop():
    base = os.getenv("LOCALAPPDATA")
    return Path(base) / "OrcaMesh" / "desktop.json" if base else None


def import_legacy(roster_file, app_file=None):
    """Import only the fields we recognize, with no network access or app changes."""
    old = read(roster_file)
    cfg = new(old.get("self"))
    cfg["members"] = old.get("members")
    validate(cfg, ready=True)
    if app_file is not None and app_file.is_file():
        app = read(app_file)
        require(app.get("name") == cfg["self"] and isinstance(app.get("sources"),dict),
                "Legacy desktop settings do not belong to this controller.")
        for name, entry in [(cfg["self"], app), *app["sources"].items()]:
            require(name in cfg["members"] and isinstance(entry,dict), "Unknown legacy registrar.")
            identifier = cfg["members"][name]["installation"]
            require(hashlib.sha256(identifier.encode()).hexdigest() == entry.get("fingerprint"),
                    "Legacy roster and desktop identities do not match.")
        cfg["registrars"] = list(app["sources"])
        cfg["report_port"] = urlsplit(app["controller"]).port
        cfg["paths"].update(orca=app.get("orca") or "", pythonw=app.get("python") or "")
    cfg["paths"]["tailscale"] = shutil.which("tailscale") or ""
    return validate(cfg, ready=True)

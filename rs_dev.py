#!/usr/bin/env python3
"""rs-dev: disposable ResourceSpace dev env

Config (env vars, read on `setup`):
  RS_PLUGINS_DIR   directory containing plugins (<name>/<name>.yaml)  [./plugins]
  RS_STATE_DIR     per-project generated state                        [./.rs-dev]
  RS_PROJECT       compose project name                               [rs-dev]
  RS_PORT          host port                                          [8080]
  RS_VERSION       ResourceSpace SVN release, or 'latest'             [latest]
  UBUNTU_VERSION   Ubuntu base image tag                              [latest]
  UBUNTU_MIRROR    optional apt mirror
  RS_ADMIN_USER / RS_ADMIN_PASSWORD   (password random by default)
"""

import argparse
import os
import re
import secrets
import string
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import NoReturn

SRC_DIR = Path(__file__).resolve().parent
DOCKER_DIR = SRC_DIR / "docker"
COMPOSE_FILE = DOCKER_DIR / "compose.yaml"

PLUGINS_DIR = Path(os.environ.get("RS_PLUGINS_DIR", "plugins")).resolve()
STATE_DIR = Path(os.environ.get("RS_STATE_DIR", ".rs-dev")).resolve()
ENV_FILE = STATE_DIR / ".env"
DB_ENV_FILE = STATE_DIR / "db.env"
CONFIG_PHP = STATE_DIR / "config.php"
PLUGINS_OVERRIDE = STATE_DIR / "compose.plugins.yaml"


def gen_password() -> str:
    """Random password satisfying ResourceSpace's default policy
    (length, upper, lower, digit, symbol)."""
    chars = [
        secrets.choice(string.ascii_uppercase),
        secrets.choice(string.ascii_lowercase),
        secrets.choice(string.digits),
        secrets.choice("!@#%^*-_"),
    ] + [secrets.choice(string.ascii_letters + string.digits) for _ in range(12)]
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


def die(msg: str) -> NoReturn:
    sys.exit(f"error: {msg}")


def read_env(path: Path) -> dict[str, str]:
    env = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            env[key] = value
    return env


def write_env(path: Path, values: dict[str, str]) -> None:
    path.write_text("".join(f"{k}={v}\n" for k, v in values.items()))


def need_state() -> dict[str, str]:
    if not ENV_FILE.exists():
        die("not set up; run 'rs-dev setup'")
    return read_env(ENV_FILE)


def compose(*args: str, capture: bool = False, check: bool = True):
    cmd = [
        "docker",
        "compose",
        "--project-directory",
        str(DOCKER_DIR),
        "--env-file",
        str(ENV_FILE),
        "-f",
        str(COMPOSE_FILE),
    ]
    if PLUGINS_OVERRIDE.exists():
        cmd += ["-f", str(PLUGINS_OVERRIDE)]
    cmd += list(args)
    env = os.environ.copy()
    if args and args[0] in ("build", "up") and ENV_FILE.exists():
        # Busts the cached SVN checkout layer when the release branch changes.
        env["RS_REVISION"] = release_revision(read_env(ENV_FILE)["RS_VERSION"])
    return subprocess.run(cmd, check=check, text=True, capture_output=capture, env=env)


RELEASES_URL = "https://svn.resourcespace.com/svn/rs/releases"


def fetch(url: str) -> str:
    try:
        with urllib.request.urlopen(url, timeout=15) as r:
            return r.read().decode(errors="replace")
    except (urllib.error.URLError, OSError) as e:
        die(f"could not reach {url}: {e}")


def vkey(version: str) -> tuple[int, ...]:
    return tuple(int(p) for p in version.split("."))


def list_releases() -> list[str]:
    """Release branches (e.g. '11.0') from the SVN listing, oldest first."""
    found = set(re.findall(r'href="(\d+\.\d+)/"', fetch(RELEASES_URL + "/")))
    if not found:
        die("no releases found in the ResourceSpace SVN listing")
    return sorted(found, key=vkey)


def resolve_version(version: str) -> str:
    """Turn 'latest' into a concrete release; validate anything else."""
    releases = list_releases()
    if version == "latest":
        return releases[-1]
    if version not in releases:
        die(f"unknown release {version!r}; available: {', '.join(releases[-8:])}")
    return version


def release_revision(version: str) -> str:
    """Current SVN revision of a release branch ('' if it can't be determined)."""
    try:
        with urllib.request.urlopen(f"{RELEASES_URL}/{version}/", timeout=15) as r:
            m = re.search(r"Revision (\d+)", r.read().decode(errors="replace"))
            return m.group(1) if m else ""
    except (urllib.error.URLError, OSError):
        return ""


def find_plugins() -> list[str]:
    if not PLUGINS_DIR.is_dir():
        return []
    return sorted(
        p.name
        for p in PLUGINS_DIR.iterdir()
        if p.is_dir() and (p / f"{p.name}.yaml").exists()
    )


def cmd_setup(_args) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)

    if not ENV_FILE.exists():
        write_env(
            ENV_FILE,
            {
                "RS_PROJECT": os.environ.get("RS_PROJECT", "rs-dev"),
                "RS_STATE_DIR": str(STATE_DIR),
                "RS_PORT": os.environ.get("RS_PORT", "8080"),
                "RS_VERSION": resolve_version(os.environ.get("RS_VERSION", "latest")),
                "UBUNTU_VERSION": os.environ.get("UBUNTU_VERSION", "latest"),
                "UBUNTU_MIRROR": os.environ.get("UBUNTU_MIRROR", ""),
                "RS_ADMIN_USER": os.environ.get("RS_ADMIN_USER", "admin"),
                "RS_ADMIN_PASSWORD": os.environ.get(
                    "RS_ADMIN_PASSWORD", gen_password()
                ),
            },
        )
        print(f"wrote {ENV_FILE}")

    if not DB_ENV_FILE.exists():
        write_env(
            DB_ENV_FILE,
            {
                "MYSQL_DATABASE": "resourcespace",
                "MYSQL_USER": "resourcespace_rw",
                "MYSQL_PASSWORD": secrets.token_hex(16),
                "MYSQL_ROOT_PASSWORD": secrets.token_hex(20),
            },
        )
        DB_ENV_FILE.chmod(0o600)

    # Must exist as a file before mounting, and be writable by www-data inside
    # the container so the web installer can write it.
    CONFIG_PHP.touch()
    CONFIG_PHP.chmod(0o666)

    sync_plugins()


def sync_plugins() -> None:
    """Regenerate the compose override that bind-mounts each plugin."""
    plugins = find_plugins()
    lines = ["# generated by rs-dev; do not edit", "services:", "  resourcespace:"]
    if plugins:
        lines.append("    volumes:")
        lines += [
            f'      - "{PLUGINS_DIR / name}:/var/www/html/plugins/{name}"'
            for name in plugins
        ]
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    PLUGINS_OVERRIDE.write_text("\n".join(lines) + "\n")
    print(f"mounted {len(plugins)} plugin(s)")

    # Pick up new mounts if the container is already running.
    if ENV_FILE.exists():
        ps = compose("ps", "-q", "resourcespace", capture=True, check=False)
        if ps.stdout.strip():
            compose("up", "-d", "resourcespace")


def cmd_plugins(args) -> None:
    if args.action == "sync":
        sync_plugins()
    else:
        plugins = find_plugins()
        print("\n".join(plugins) if plugins else f"no plugins in {PLUGINS_DIR}")


def cmd_up(_args) -> None:
    need_state()
    compose("up", "--build", "-d")


def cmd_down(_args) -> None:
    need_state()
    compose("down")


def cmd_logs(args) -> None:
    need_state()
    compose("logs", "-f", *args.services)


def cmd_shell(_args) -> None:
    need_state()
    compose("exec", "resourcespace", "bash")


def cmd_status(_args) -> None:
    need_state()
    compose("ps")


def wait_ready(url: str, timeout: int = 120) -> None:
    print(f"waiting for {url} ...")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"{url}/pages/setup.php", timeout=5) as r:
                if r.status == 200:
                    return
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(2)
    die("ResourceSpace did not become ready in time")


def cmd_install(_args) -> None:
    env = need_state()
    db = read_env(DB_ENV_FILE)
    url = f"http://localhost:{env['RS_PORT']}"
    wait_ready(url)

    form = {
        "defaultlanguage": "en",
        "mysql_server": "mariadb",
        "mysql_username": db["MYSQL_USER"],
        "mysql_password": db["MYSQL_PASSWORD"],
        "mysql_db": db["MYSQL_DATABASE"],
        "applicationname": "ResourceSpace",
        # setup.php fetches this from *inside* the container (port 80), so the
        # host port is unreachable there; the real URL is patched in afterwards.
        "baseurl": "http://localhost",
        "admin_fullname": "Admin User",
        "admin_email": "admin@example.com",
        "admin_username": env["RS_ADMIN_USER"],
        "admin_password": env["RS_ADMIN_PASSWORD"],
        "email_from": "noreply@example.com",
        "imagemagick_path": "/usr/bin",
        "ghostscript_path": "/usr/bin",
        "ffmpeg_path": "/usr/bin",
        "exiftool_path": "/usr/bin",
        "pdftotext_path": "/usr/bin",
        "smtp_port": "25",
        "submit": "Begin installation!",
    }
    data = urllib.parse.urlencode(form).encode()
    try:
        with urllib.request.urlopen(f"{url}/pages/setup.php", data, timeout=300) as r:
            body = r.read().decode(errors="replace")
    except (urllib.error.URLError, OSError) as e:
        die(f"request to ResourceSpace failed: {e}")

    if "login.php" not in body:
        text = re.sub(r"<[^>]*>", "", body)
        tail = [ln for ln in text.splitlines() if ln.strip()][-20:]
        print("\n".join(tail), file=sys.stderr)
        die("installation failed (see output above)")

    # Replace the in-container URL with the one reachable from the host.
    cfg = CONFIG_PHP.read_text()
    cfg, n = re.subn(
        r"""^(\$baseurl\s*=\s*)(['"]).*?\2""",
        lambda m: f"{m.group(1)}'{url}'",
        cfg,
        flags=re.MULTILINE,
    )
    if n != 1:
        die(f"could not set $baseurl in {CONFIG_PHP}")
    CONFIG_PHP.write_text(cfg)

    print(
        f"\ninstalled.\n  URL:      {url}\n"
        f"  Username: {env['RS_ADMIN_USER']}\n  Password: {env['RS_ADMIN_PASSWORD']}"
    )


def cmd_init(args) -> None:
    cmd_setup(args)
    cmd_up(args)
    cmd_install(args)


def cmd_versions(_args) -> None:
    current = read_env(ENV_FILE).get("RS_VERSION") if ENV_FILE.exists() else None
    releases = list_releases()
    for v in releases[-10:]:
        tags = [
            t
            for t, ok in (("current", v == current), ("latest", v == releases[-1]))
            if ok
        ]
        print(f"{v}  {' '.join(f'({t})' for t in tags)}".rstrip())


def cmd_upgrade(args) -> None:
    env = need_state()
    current = env["RS_VERSION"]
    target = resolve_version(args.version)
    if vkey(target) < vkey(current):
        die(f"downgrading {current} -> {target} is not supported by ResourceSpace")

    if args.fresh:
        print(f"This deletes containers and volumes (data), then reinstalls {target}.")
        if input("Are you sure? (yes/no): ").strip() != "yes":
            print("cancelled")
            return
        compose("down", "-v")
        CONFIG_PHP.write_text("")
    print(
        f"upgrading {current} -> {target}"
        + (" (rebuilding same release)" if target == current else "")
    )

    env["RS_VERSION"] = target
    write_env(ENV_FILE, env)
    compose("build", "--pull")
    compose("up", "-d")
    if args.fresh:
        cmd_install(args)
    else:
        print(
            "done. Existing data was kept; ResourceSpace upgrades its database "
            "on the next page load (log in to trigger it). Use --fresh to reinstall."
        )


def cmd_clean(_args) -> None:
    need_state()
    print(f"This deletes containers, volumes and {STATE_DIR}.")
    if input("Are you sure? (yes/no): ").strip() != "yes":
        print("cancelled")
        return
    compose("down", "-v")
    import shutil

    shutil.rmtree(STATE_DIR)


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="rs-dev", description="Disposable ResourceSpace dev environment."
    )
    sub = parser.add_subparsers(dest="command")

    for name, fn, help_ in [
        ("init", cmd_init, "setup + up + install"),
        ("setup", cmd_setup, "generate state (.env, db creds, plugin mounts)"),
        ("up", cmd_up, "build and start containers"),
        ("install", cmd_install, "run the ResourceSpace web installer (first run)"),
        ("down", cmd_down, "stop containers"),
        ("clean", cmd_clean, "remove containers, volumes and state"),
        ("shell", cmd_shell, "bash in the resourcespace container"),
        ("status", cmd_status, "docker compose ps"),
    ]:
        sub.add_parser(name, help=help_).set_defaults(fn=fn)

    sub.add_parser(
        "versions", help="list available ResourceSpace releases"
    ).set_defaults(fn=cmd_versions)

    p = sub.add_parser("upgrade", help="switch to a newer release and rebuild")
    p.add_argument(
        "version", nargs="?", default="latest", help="release (default: latest)"
    )
    p.add_argument("--fresh", action="store_true", help="wipe data and reinstall")
    p.set_defaults(fn=cmd_upgrade)

    p = sub.add_parser("logs", help="follow logs")
    p.add_argument("services", nargs="*")
    p.set_defaults(fn=cmd_logs)

    p = sub.add_parser("plugins", help="list or sync plugin mounts")
    p.add_argument("action", nargs="?", choices=["list", "sync"], default="list")
    p.set_defaults(fn=cmd_plugins)

    args = parser.parse_args()
    if args.command is None:
        parser.print_help()
        sys.exit(0)
    try:
        args.fn(args)
    except subprocess.CalledProcessError as e:
        sys.exit(e.returncode)
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()

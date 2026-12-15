#!/usr/bin/env python3
"""rs-dev: disposable ResourceSpace dev env

Config, read on every run:
  RS_PLUGINS_DIR   directory containing plugins (<name>/<name>.yaml)    [./plugins]
  RS_STATE_DIR     per-project generated state                          [./.rs-dev]
  RS_PORT          host port                                            [8080]
  UBUNTU_VERSION   Ubuntu base image tag                                [latest]
  UBUNTU_MIRROR    optional apt mirror
State, resolved on first `setup` and locked in <state dir>/state.env:
  RS_PROJECT       compose project name (= volumes)                     [rs-dev-<dirname>-<hash>]
  RS_VERSION       release or 'latest'; change it with `rs-dev upgrade` [latest]
  RS_ADMIN_USER / RS_ADMIN_PASSWORD   seed the admin account            [admin / random]
"""

import argparse
import hashlib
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

CONFIG_PREFIXES = ("RS_", "UBUNTU_")


def parse_dotenv(path: Path) -> dict[str, str]:
    """rs-dev keys (RS_*, UBUNTU_*) from a .env file; other keys are ignored."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.removeprefix("export ").split("=", 1)
        key, value = key.strip(), value.strip()
        if value[:1] in ("'", '"') and value.endswith(value[0]) and len(value) > 1:
            value = value[1:-1]
        else:
            value = value.split(" #", 1)[0].rstrip()
        if key.startswith(CONFIG_PREFIXES) and value:  # empty = unset
            values[key] = value
    return values


def find_project_root() -> Path:
    cwd = Path.cwd()
    state_dir = Path(os.environ.get("RS_STATE_DIR", ".rs-dev"))
    for d in (cwd, *cwd.parents):
        if not state_dir.is_absolute() and (d / state_dir).is_dir():
            return d
        if parse_dotenv(d / ".env"):
            return d
        if (d / ".git").exists():
            break
    return cwd


PROJECT_ROOT = find_project_root()
if PROJECT_ROOT != Path.cwd():
    print(f"rs-dev: using project at {PROJECT_ROOT}", file=sys.stderr)
    os.chdir(PROJECT_ROOT)

# environment > ./.env > defaults.
for _key, _value in parse_dotenv(PROJECT_ROOT / ".env").items():
    os.environ.setdefault(_key, _value)

SRC_DIR = Path(__file__).resolve().parent
PLUGINS_DIR = Path(os.environ.get("RS_PLUGINS_DIR", "plugins")).resolve()
STATE_DIR = Path(os.environ.get("RS_STATE_DIR", ".rs-dev")).resolve()
DOCKER_DIR = SRC_DIR / "docker"
COMPOSE_FILE = DOCKER_DIR / "compose.yaml"
STATE_FILE = STATE_DIR / "state.env"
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


def warn(msg: str) -> None:
    print(f"warning: {msg}", file=sys.stderr)


def read_state() -> dict[str, str] | None:
    return read_env(STATE_FILE) if STATE_FILE.exists() else None


def need_state() -> dict[str, str]:
    """Effective settings: config from the environment + locked state."""
    state = read_state()
    if state is None:
        die("not set up; run 'rs-dev setup'")

    # Locked values: report drift rather than silently applying it.
    project = os.environ.get("RS_PROJECT", state["RS_PROJECT"])
    if project != state["RS_PROJECT"]:
        warn(
            f"RS_PROJECT={project} is ignored: this project's containers and "
            f"data live under {state['RS_PROJECT']}. To switch, run 'rs-dev clean' "
            f"(deletes them) and then 'rs-dev init'."
        )
    requested = os.environ.get("RS_VERSION", "latest")
    current = state["RS_VERSION"]
    if requested not in ("latest", current):
        if not re.fullmatch(r"\d+\.\d+", requested):
            hint = "expected a release like 11.0 or 'latest'"
        elif vkey(requested) > vkey(current):
            hint = f"run 'rs-dev upgrade {requested}'"
        else:
            hint = (
                f"ResourceSpace can't downgrade; 'rs-dev upgrade --fresh "
                f"{requested}' reinstalls (deletes data)"
            )
        warn(f"RS_VERSION={requested} is set, but this project is on {current}; {hint}")
    for key in ("RS_ADMIN_USER", "RS_ADMIN_PASSWORD"):
        if os.environ.get(key, state[key]) != state[key]:
            warn(f"{key} is ignored: the admin account already exists")

    return {
        **state,
        "RS_STATE_DIR": str(STATE_DIR),
        "RS_PORT": os.environ.get("RS_PORT", "8080"),
        "UBUNTU_VERSION": os.environ.get("UBUNTU_VERSION", "latest"),
        "UBUNTU_MIRROR": os.environ.get("UBUNTU_MIRROR", ""),
    }


def base_url(settings: dict[str, str]) -> str:
    return f"http://localhost:{settings['RS_PORT']}"


def compose(
    settings: dict[str, str], *args: str, capture: bool = False, check: bool = True
):
    cmd = [
        "docker",
        "compose",
        "--project-directory",
        str(DOCKER_DIR),
        "-f",
        str(COMPOSE_FILE),
    ]
    if PLUGINS_OVERRIDE.exists():
        cmd += ["-f", str(PLUGINS_OVERRIDE)]
    cmd += list(args)
    # Pass the effective settings explicitly so compose can never see values
    # that differ from what rs-dev uses itself.
    env = os.environ.copy()
    env.update({k: v for k, v in settings.items() if not k.startswith("RS_ADMIN")})
    if args and args[0] in ("build", "up"):
        env["RS_REVISION"] = current_revision(settings["RS_VERSION"])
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


def current_revision(version: str) -> str:
    state = read_state() or {}
    same = state.get("RS_VERSION") == version
    known = state.get("RS_REVISION", "") if same else ""
    rev = release_revision(version)
    if not rev:
        return known
    if same and rev != known:
        state["RS_REVISION"] = rev
        write_env(STATE_FILE, state)
    return rev


def find_plugins() -> list[str]:
    if not PLUGINS_DIR.is_dir():
        return []
    return sorted(
        p.name
        for p in PLUGINS_DIR.iterdir()
        if p.is_dir() and (p / f"{p.name}.yaml").exists()
    )


def default_project() -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "-", PROJECT_ROOT.name.lower()).strip("-_")
    digest = hashlib.sha256(str(PROJECT_ROOT).encode()).hexdigest()[:6]
    return f"rs-dev-{slug}-{digest}" if slug else f"rs-dev-{digest}"


def ensure_gitignored() -> None:
    """Add state dir to ./.gitignore, if inside a git repo."""
    cwd = PROJECT_ROOT
    if not any((d / ".git").exists() for d in (cwd, *cwd.parents)):
        return
    try:
        rel = STATE_DIR.relative_to(cwd).as_posix()
    except ValueError:
        return  # state dir lives outside this project
    gitignore = cwd / ".gitignore"
    text = gitignore.read_text() if gitignore.exists() else ""
    variants = {rel, f"{rel}/", f"/{rel}", f"/{rel}/"}
    if any(line.strip() in variants for line in text.splitlines()):
        return
    if text and not text.endswith("\n"):
        text += "\n"
    gitignore.write_text(f"{text}/{rel}/\n")
    print(f"added /{rel}/ to {gitignore}")


def cmd_setup(_args) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    ensure_gitignored()

    if read_state() is None:
        write_env(
            STATE_FILE,
            {
                "RS_PROJECT": os.environ.get("RS_PROJECT", default_project()),
                "RS_VERSION": resolve_version(os.environ.get("RS_VERSION", "latest")),
                "RS_ADMIN_USER": os.environ.get("RS_ADMIN_USER", "admin"),
                "RS_ADMIN_PASSWORD": os.environ.get(
                    "RS_ADMIN_PASSWORD", gen_password()
                ),
            },
        )
        STATE_FILE.chmod(0o600)
        print(f"wrote {STATE_FILE}")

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
    if STATE_FILE.exists():
        settings = need_state()
        ps = compose(settings, "ps", "-q", "resourcespace", capture=True, check=False)
        if ps.stdout.strip():
            compose(settings, "up", "-d", "resourcespace")


def cmd_plugins(args) -> None:
    if args.action == "sync":
        sync_plugins()
    else:
        plugins = find_plugins()
        print("\n".join(plugins) if plugins else f"no plugins in {PLUGINS_DIR}")


def sync_baseurl(url: str) -> None:
    """Point $baseurl in the installed config.php at the current host URL
    (no-op before install). PHP rereads it per request, so no restart needed."""
    cfg = CONFIG_PHP.read_text() if CONFIG_PHP.exists() else ""
    m = re.search(r"""^\$baseurl\s*=\s*(['"])(.*?)\1""", cfg, flags=re.MULTILINE)
    if not m or m.group(2) == url:
        return
    CONFIG_PHP.write_text(cfg[: m.start()] + f"$baseurl = '{url}'" + cfg[m.end() :])
    print(f"baseurl: {m.group(2)} -> {url}")


def cmd_up(_args) -> None:
    settings = need_state()
    compose(settings, "up", "--build", "-d")
    sync_baseurl(base_url(settings))


def cmd_down(_args) -> None:
    compose(need_state(), "down")


def cmd_logs(args) -> None:
    compose(need_state(), "logs", "-f", *args.services)


def cmd_shell(_args) -> None:
    compose(need_state(), "exec", "resourcespace", "bash")


def cmd_status(_args) -> None:
    compose(need_state(), "ps")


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


def admin_api_key(settings: dict[str, str]) -> str:
    """Ask ResourceSpace for the installed admin user's private API key."""
    php = (
        'require "include/boot.php"; '
        'require_once "include/api_functions.php"; '
        "$user = get_user_by_username($argv[1]); "
        'if ($user === false) { fwrite(STDERR, "Admin user not found\\n"); exit(1); } '
        "echo get_api_key($user);"
    )
    result = compose(
        settings,
        "exec",
        "-T",
        "resourcespace",
        "php",
        "-r",
        php,
        "--",
        settings["RS_ADMIN_USER"],
        capture=True,
        check=False,
    )
    key = result.stdout.strip()
    if result.returncode != 0 or not re.fullmatch(r"[0-9a-f]{64}", key):
        detail = result.stderr.strip()
        die("could not retrieve the admin API key" + (f": {detail}" if detail else ""))
    return key


def cmd_install(_args) -> None:
    env = need_state()
    db = read_env(DB_ENV_FILE)
    url = base_url(env)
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
    sync_baseurl(url)
    if f"'{url}'" not in CONFIG_PHP.read_text():
        die(f"could not set $baseurl in {CONFIG_PHP}")

    api_key = admin_api_key(env)
    print(
        f"\ninstalled.\n  URL:      {url}\n"
        f"  Username: {env['RS_ADMIN_USER']}\n"
        f"  Password: {env['RS_ADMIN_PASSWORD']}\n"
        f"  API key:  {api_key}"
    )


def cmd_init(args) -> None:
    cmd_setup(args)
    cmd_up(args)
    cmd_install(args)


def cmd_versions(_args) -> None:
    state = read_state()
    current = state["RS_VERSION"] if state else None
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
    target = resolve_version(args.version or os.environ.get("RS_VERSION", "latest"))
    if vkey(target) < vkey(current) and not args.fresh:
        die(
            f"ResourceSpace can't downgrade {current} -> {target} in place; "
            f"use 'rs-dev upgrade --fresh {target}' (deletes data)"
        )

    if args.fresh:
        print(f"This deletes containers and volumes (data), then reinstalls {target}.")
        if input("Are you sure? (yes/no): ").strip() != "yes":
            print("cancelled")
            return
        compose(env, "down", "-v")
        CONFIG_PHP.write_text("")
    print(
        f"upgrading {current} -> {target}"
        + (" (rebuilding same release)" if target == current else "")
    )

    env["RS_VERSION"] = target
    compose(env, "build", "--pull")  # raises on failure: state keeps old version
    state = read_env(STATE_FILE)
    state["RS_VERSION"] = target
    state.pop("RS_REVISION", None)  # belonged to the old release
    write_env(STATE_FILE, state)
    compose(env, "up", "-d")
    sync_baseurl(base_url(env))
    if args.fresh:
        cmd_install(args)
    else:
        print(
            "done. Existing data was kept; ResourceSpace upgrades its database "
            "on the next page load (log in to trigger it). Use --fresh to reinstall."
        )


def cmd_clean(_args) -> None:
    settings = need_state()
    print(f"This deletes containers, volumes and {STATE_DIR}.")
    if input("Are you sure? (yes/no): ").strip() != "yes":
        print("cancelled")
        return
    compose(settings, "down", "-v")
    import shutil

    shutil.rmtree(STATE_DIR)


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="rs-dev", description="Disposable ResourceSpace dev environment."
    )
    sub = parser.add_subparsers(dest="command")

    for name, fn, help_ in [
        ("init", cmd_init, "setup + up + install"),
        ("setup", cmd_setup, "generate state (version lock, creds, plugin mounts)"),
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
        "version",
        nargs="?",
        help="release or 'latest' (default: $RS_VERSION, else latest)",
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

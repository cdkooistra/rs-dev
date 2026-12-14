# rs-dev

Disposable [ResourceSpace](https://www.resourcespace.com) development environment (Docker: Apache/PHP + MariaDB).

## Quickstart

Requires Docker and Python (available in devenv shell):

```sh
cd my-plugins-repo          # contains plugins/<name>/<name>.yaml
python3 /path/to/rs-dev/rs_dev.py init
```

`init`:

- `setup` (generate credentials + plugin mounts in `./.rs-dev/`)
- `up` (build + start)
- `install` (run the web installer)

The admin password is random and printed at the end (also in `.rs-dev/.env`).

## Commands

`init setup up install down clean shell logs status versions upgrade plugins [list|sync]`
(also available as `just <cmd>` using the justfile).

After adding a plugin directory, run `rs-dev plugins sync` to mount it.

`rs-dev versions` lists releases. `rs-dev upgrade [version] [--fresh]` moves to a
newer release (default `latest`), rebuilding the image; data is kept unless
`--fresh`.

## Configuration (environment variables)

| Variable                              | Default          |                                                                |
| ------------------------------------- | ---------------- | -------------------------------------------------------------- |
| `RS_PLUGINS_DIR`                      | `./plugins`      | directory of plugins (`<name>/<name>.yaml`)                    |
| `RS_STATE_DIR`                        | `./.rs-dev`      | generated state (gitignore it)                                 |
| `RS_PROJECT`                          | `rs-dev-<dir>`   | compose project name                                           |
| `RS_PORT`                             | `8080`           | host port                                                      |
| `RS_VERSION`                          | `latest`         | ResourceSpace release (`latest` is resolved from SVN at setup) |
| `UBUNTU_VERSION`                      | `latest`         | Ubuntu base image (better practice is to pin a version) tag    |
| `UBUNTU_MIRROR`                       | –                | e.g. `http://nl.archive.ubuntu.com/ubuntu`                     |
| `RS_ADMIN_USER` / `RS_ADMIN_PASSWORD` | `admin` / random |                                                                |

These are read on `setup` and stored in `.rs-dev/.env`; delete it (or `clean`) to change them.

## Usage

To use `rs-dev` from another project, the ideal approach is to use devenv:

`devenv.yaml`:

```yaml
inputs:
  # ...
  rs-dev:
    url: github:cdkooistra/rs-dev
    flake: false
  # ...
imports:
  - rs-dev
```

Then `rs-dev init` works inside that project's shell.

It is also possible to set the env vars:

`devenv.nix`:

```nix
{ ... }:
{
  # ...
  env = {
    RS_PORT = "8090";
    RS_VERSION = "11.0";
    # RS_PLUGINS_DIR = "./plugins";   # this is the default
  };
  # ...
}
```

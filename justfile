rs := justfile_directory() / "rs_dev.py"

default:
    @just --list

init:
    @{{ rs }} init
setup:
    @{{ rs }} setup
up:
    @{{ rs }} up
install:
    @{{ rs }} install
down:
    @{{ rs }} down
clean:
    @{{ rs }} clean
shell:
    @{{ rs }} shell
logs *ARGS:
    @{{ rs }} logs {{ ARGS }}
status:
    @{{ rs }} status
plugins SUB="list":
    @{{ rs }} plugins {{ SUB }}
versions:
    @{{ rs }} versions
upgrade *ARGS:
    @{{ rs }} upgrade {{ ARGS }}

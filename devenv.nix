{ pkgs, ... }:

{
  languages.python.enable = true;

  packages = with pkgs; [
    docker-client
    docker-compose
    just
  ];

  scripts.rs-dev.exec = ''
    exec python3 ${./.}/rs_dev.py "$@"
  '';
}

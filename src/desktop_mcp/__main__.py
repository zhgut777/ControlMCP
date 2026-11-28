"""Entrypoint for `python -m desktop_mcp`."""

from .server import run_server


def main() -> None:
    run_server()


if __name__ == "__main__":
    main()

"""Start S4TS from source or as a packaged application."""

from multiprocessing import freeze_support


def main():
    # A frozen Whisper worker starts this executable too. Divert it before any
    # desktop imports, permission checks, single-instance handling or Qt setup.
    freeze_support()
    from s4ts.app import run

    return run()


if __name__ == "__main__":
    raise SystemExit(main())

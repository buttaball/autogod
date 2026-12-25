"""`autogod` entry point. Imports are kept lazy so the window is up fast."""
from __future__ import annotations

import sys
import time

from .site import WEB_PORT

T0 = time.perf_counter()

USAGE = """AUTOGOD: a coding terminal for the models you run yourself

  autogod              open the chat in the current folder
  autogod --plain      same loop, no full-screen UI
  autogod --incognito  chat that is never saved or remembered
  autogod setup        what voice and screen control still need here, and how to get it
  autogod --version
"""
# The server-side half (the web brain, the app window, phone mode, automations, the family pool) ships only in the
# private build; the public release leaves those modules out, so their flags are listed only when they are here.
SERVER_USAGE = f"""
  autogod --web        the web brain: the site's server{f' on :{WEB_PORT}' if WEB_PORT else ''}
  autogod --host       link this PC to the web brain as a host (the AUTOGOD app runs it)
  autogod --pair       connect this PC to a web brain account with the code from its /app page
  autogod --app        the desktop app: the site's page in a window, on this PC's own brain, offline
  autogod join --name NAME   ask to join the family pool (family copies)
"""
SERVER_FLAGS = {"--web", "--host", "--pair", "--app", "--phone", "--automations"}


def has_server() -> bool:
    from importlib.util import find_spec
    return find_spec("autogod_code.web") is not None


def main(argv: list[str] | None = None) -> int:
    a = list(sys.argv[1:] if argv is None else argv)
    if "-h" in a or "--help" in a:
        print(USAGE + (SERVER_USAGE if has_server() else ""))
        return 0
    if ((SERVER_FLAGS & set(a)) or (a and a[0] == "join")) and not has_server():
        print("That part of AUTOGOD (the web brain, app window, phone mode and family pool) is not in this release.")
        return 2
    if "--version" in a:
        from . import __version__
        print(__version__)
        return 0
    if a and a[0] == "setup":
        from . import setup_cmd
        return setup_cmd.main(a[1:])
    if a and a[0] == "join":
        from . import family
        name = a[a.index("--name") + 1] if "--name" in a and len(a) > a.index("--name") + 1 else ""
        if not name.strip():
            print("Usage: autogod-code join --name <your name>")
            return 1
        return family.join(name.strip())
    if not {"--phone", "--web", "--host", "--pair", "--app", "--automations", "--shot", "--startup-bench"} & set(a):
        from . import __version__, agreement, timeline  # the agreement shows while the app imports behind it
        age = timeline.process_age()
        timeline.start("launch", "python up", at=T0)
        timeline.fact("launch", python_start_s=round(age - (time.perf_counter() - T0), 2) if age is not None else None)

        def warm() -> None:
            __import__("autogod_code.plain" if "--plain" in a else "autogod_code.ui.app")
            from . import mcp_link
            mcp_link.warm()                            # ~1 s of SDK import, done before YES instead of after
            timeline.mark("launch", "app loaded")
        agreement.preload(warm)
        if not agreement.gate(__version__):
            return 0
    if "--host" in a:                                   # no agreement or family gate: the app window is the front
        import asyncio
        from .web.hostlink import run_host
        return asyncio.run(run_host())
    if "--pair" in a:                                   # no gates either: it only saves this PC's key
        from .web import pair
        return pair.main(a)
    if "--app" in a:                                    # the desktop app (AUTOGOD.exe): its window is the front too
        from .web.desktop import run
        return run(a)
    if "--shot" not in a and "--startup-bench" not in a:
        from . import config, family
        try:
            cfg = config.load()
        except config.ConfigError as e:     # their own edit of config.yaml: say which line or key, not a traceback
            print(f"AUTOGOD can't start: {e}")
            return 2
        stop = family.startup(cfg)
        if stop is not None:
            return stop
    if "--plain" in a:
        import asyncio
        from .plain import run_plain
        return asyncio.run(run_plain("--incognito" in a))
    if "--phone" in a:
        import asyncio
        from .phone import run_phone
        return asyncio.run(run_phone())
    if "--web" in a:
        import asyncio
        from .web.server import run_web
        return asyncio.run(run_web())
    if "--automations" in a:
        import asyncio
        from .automations import run_automations
        return asyncio.run(run_automations())
    if "--shot" in a:  # headless screenshot for design review: --shot DIR
        import asyncio
        from .ui.shots import shots
        out = a[a.index("--shot") + 1] if len(a) > a.index("--shot") + 1 else "design"
        asyncio.run(shots(out))
        return 0
    if "--startup-bench" in a:  # headless: time from process start to the input being ready
        from .ui.app import CodeApp
        app = CodeApp(bench=T0)
        app.run(headless=True, size=(140, 40))
        print(f"startup to input ready: {app.bench_s * 1000:.0f} ms (headless, after interpreter start)")
        return 0
    from .ui.app import CodeApp
    app = CodeApp()
    app.run()
    finish(app)
    return app.return_code or 0


def finish(app) -> None:
    """After the screen is gone: when the update button asked for a restart, run the same Python with the same
    arguments again, in the same folder. (updater.reexec does not return.)"""
    if getattr(app, "restart_requested", False):
        from . import updater
        updater.reexec()


if __name__ == "__main__":
    sys.exit(main())

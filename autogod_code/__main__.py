"""`python -m autogod_code`: what the launchers run, so no autogod-code.exe is held open while pip works."""
from .updater import should_supervise, supervise_self

if should_supervise():       # Windows, in a terminal: a thin waiting parent, before the app is ever loaded
    raise SystemExit(supervise_self())

from .cli import main  # noqa: E402

raise SystemExit(main())

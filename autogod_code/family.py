"""Family copies: join the pool, and update on every start.

Only active when the config says `family: true`. The pool is the seat address with /v1 stripped; a person is known by
the Bearer key in KEYS/<seat-id>.key. Every network step fails soft: offline means the local config, one dim line.
"""
from __future__ import annotations

import http.client
import json
import os
import secrets
import time
import socket
import subprocess
import sys
import urllib.error
import urllib.request

from . import __version__, config, problems, site, updater

REEXEC_ENV = "AUTOGOD_FAMILY_REEXEC"
UPDATE_BUDGET_S = 8
ME_TIMEOUT_S = 4
# What /pool/me said about the rules, for the app to read. Unknown (offline, old pool) counts as signed: nothing to show.
STATE: dict = {"signed": True, "rules_version": 0}


def dim(text: str) -> None:
    print(f"\x1b[2m{text}\x1b[0m")


def seat_of(cfg):
    return cfg.seats.get(cfg.default_seat)


def read_key(seat) -> str:
    p = config.expand(seat.api_key_file) if seat.api_key_file else config.key_path(seat.id)
    try:
        return p.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _request(url: str, key: str, body: dict | None, timeout: float) -> tuple[int, dict]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if body is not None else "GET",
                                 headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            status, raw = r.status, r.read()
    except urllib.error.HTTPError as e:
        with e:                                  # the error holds the reply's socket: close it once read
            status, raw = e.code, e.read()
    except http.client.HTTPException as e:       # cut off half way, or not HTTP at all: the same as not reachable
        raise OSError(f"the pool at {url} broke off ({type(e).__name__})") from e
    try:
        out = json.loads(raw.decode("utf-8") or "{}")      # an empty body is {}
    except ValueError as e:
        raise ValueError(f"the pool at {url} sent a reply that is not JSON (HTTP {status}): {e}") from e
    if not isinstance(out, dict):
        raise ValueError(f"the pool at {url} sent a reply that is not a JSON object (HTTP {status})")
    return status, out


def join(name: str) -> int:
    """`autogod-code join --name Sam`: make a key if the seat has none, then ask the pool to let this computer in."""
    cfg = config.load()
    seat = seat_of(cfg)
    if seat is None:
        print("No default seat is set in the config.")
        return 1
    if seat.error:                # the privacy gate refused its address: the key and this PC's name stay here
        print(f"The default seat can't be used: {seat.error}")
        return 1
    if not read_key(seat):
        try:
            config.write_key(seat.id, secrets.token_urlsafe(32))
        except config.SaveFailed as e:
            print(e)
            return 1
    try:
        status, _ = _request(seat.root + "/pool/join", read_key(seat),
                             {"name": name, "device": socket.gethostname()}, 10)
    except (OSError, ValueError) as e:
        print(f"Couldn't reach the pool: {getattr(e, 'reason', e)}")
        return 1
    if status not in (200, 202):
        print(f"The pool said no (HTTP {status}).")
        return 1
    print(f"Asked to join. {site.POOL_OWNER} approves it on their side.")
    return 0


def _vtuple(v: str) -> tuple:
    out = []
    for part in str(v).split("."):
        digits = "".join(ch for ch in part if ch.isdigit())
        out.append(int(digits) if digits else 0)
    return tuple(out)


def too_old(need: str, have: str = __version__) -> bool:
    return bool(need) and _vtuple(need) > _vtuple(have)


def disk_version() -> str:
    """The version now on disk (after an update), read without importing it."""
    try:
        text = (updater.ROOT / "autogod_code" / "__init__.py").read_text(encoding="utf-8")
    except OSError:
        return __version__
    for line in text.splitlines():
        if line.startswith("__version__"):
            return line.split("=", 1)[1].strip().strip("\"'")
    return __version__


def update(branch: str, budget: float | None = UPDATE_BUDGET_S) -> bool:
    """Fetch and fast-forward onto `branch` with tools/update.py. True when new code arrived. Never raises."""
    script = updater.ROOT / "tools" / "update.py"
    if budget is not None:
        # The budget only covers finding out whether there is anything new; a real update runs to the end,
        # because killing pip part-way leaves a copy that may not start.
        def git(*a, t=budget):
            return subprocess.run(["git", *a], cwd=str(updater.ROOT), capture_output=True, text=True, timeout=t,
                                  stdin=subprocess.DEVNULL, creationflags=updater.NOWINDOW)
        try:
            if git("fetch", "--quiet", "origin", branch).returncode != 0:
                dim("Couldn't check for updates. Continuing on this version.")
                return False
            if git("rev-parse", "HEAD").stdout.strip() == git("rev-parse", f"origin/{branch}").stdout.strip():
                return False
        except subprocess.TimeoutExpired:
            dim("Couldn't reach the update server in time. Continuing on this version.")
            return False
        except (OSError, subprocess.SubprocessError):
            dim("Couldn't check for updates. Continuing on this version.")
            return False
        print("Updating AUTOGOD...", flush=True)
        budget = 600
    try:
        p = subprocess.run([sys.executable, str(script), "--branch", branch], cwd=str(updater.ROOT),
                           capture_output=True, text=True, timeout=budget, stdin=subprocess.DEVNULL,
                           creationflags=updater.NOWINDOW, encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        dim("Couldn't finish checking for updates in time. Continuing on this version.")
        return False
    except (OSError, subprocess.SubprocessError):
        dim("Couldn't check for updates. Continuing on this version.")
        return False
    if p.returncode != 0:
        dim("Couldn't update right now. Continuing on this version.")
        return False
    return (p.stdout or "").strip().startswith("updated to")


def _restart() -> None:
    os.environ[REEXEC_ENV] = "1"
    updater.reexec()


def startup(cfg) -> int | None:
    """Run before the app. Returns an exit code to stop with, or None to carry on. Does nothing unless family."""
    if not cfg.family:
        return None
    first_pass = not os.environ.pop(REEXEC_ENV, None)     # popped: the next open checks for updates again
    if first_pass and update(cfg.update_branch):
        _restart()
        return None
    seat = seat_of(cfg)
    if seat is None or seat.error:    # an address the privacy gate refused is never sent the key (the app says why)
        return None
    key = read_key(seat)
    if not key:
        print("This computer isn't joined. Run: autogod-code join --name <your name>")
        return 0
    try:
        status, info = _request(seat.root + "/pool/me", key, None, ME_TIMEOUT_S)
    except OSError:
        dim(f"Can't reach {site.POOL_OWNER}'s computer. Using your saved settings.")
        return None
    except ValueError as e:
        dim(f"{site.POOL_OWNER}'s computer sent an answer I can't read ({e}). Using your saved settings.")
        return None
    if status == 403:
        if "off" in str(info.get("error") or ""):
            print("AUTOGOD is turned off on this computer.")
            msg = str(info.get("message") or "").strip()
            if msg:
                print(msg)
        else:
            print("This computer isn't joined. Run: autogod-code join --name <your name>")
        return 0
    if status != 200:
        dim(f"{site.POOL_OWNER}'s computer gave an odd answer. Using your saved settings.")
        return None
    if info.get("role") == "pending":
        print(f"Waiting for {site.POOL_OWNER} to approve this computer.")
        return 0
    need = str(info.get("min_version") or "").strip()
    if too_old(need):
        update(cfg.update_branch, None)
        if not too_old(need, disk_version()) and first_pass:
            _restart()
            return None
        print(f"AUTOGOD {need} or newer is needed on this computer, and this is {__version__}. "
              "Update it, then reopen.")
        return 0
    STATE["signed"] = bool(info.get("signed", True))
    STATE["rules_version"] = int(info.get("rules_version") or 0)
    return None


def needs_signing(cfg) -> bool:
    return bool(cfg.family and not STATE["signed"])


def agree(cfg, name: str) -> tuple[bool, str]:
    """Sign the rules: POST /pool/agree. Returns (done, words for the screen). On success writes ~/.autogod/agreement.json;
    on 409 the new rules_version is kept so the next try uses it."""
    name = " ".join(str(name).split())
    if not name:
        return False, "Type your full name to agree."
    seat = seat_of(cfg)
    if seat is None:
        return False, "No default seat is set in the config."
    try:
        status, info = _request(seat.root + "/pool/agree", read_key(seat),
                                {"name": name, "rules_version": STATE["rules_version"]}, 10)
    except OSError:
        return False, f"Can't reach {site.POOL_OWNER}'s computer. Try again in a minute."
    except ValueError as e:
        return False, f"{site.POOL_OWNER}'s computer sent an answer I can't read ({e})."
    if status == 200 and info.get("ok"):
        record = {"name": name, "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "rules_version": STATE["rules_version"]}
        try:
            config.ensure_home()
            (config.HOME / "agreement.json").write_text(json.dumps(record, indent=2), encoding="utf-8", newline="")
        except OSError as e:           # signed on the pool, but this computer has no record of it
            problems.warn(f"You signed, but this computer could not save {config.HOME / 'agreement.json'}: {e}")
        STATE["signed"] = True
        return True, ""
    if status == 409:
        if info.get("rules_version"):
            STATE["rules_version"] = int(info["rules_version"])
        try:
            s2, me = _request(seat.root + "/pool/me", read_key(seat), None, ME_TIMEOUT_S)
            if s2 == 200 and me.get("rules_version"):
                STATE["rules_version"] = int(me["rules_version"])
        except (OSError, ValueError) as e:
            problems.warn(f"The rules changed and the new version could not be read ({e}); signing may fail again.")
        return False, "The rules just changed. Read them again, then sign."
    if status == 400:
        return False, "Type your full name to agree."
    return False, f"The pool said no (HTTP {status})."

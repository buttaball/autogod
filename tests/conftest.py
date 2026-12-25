import atexit
import os
import shutil
import tempfile

import pytest

# One temp folder for the whole pytest run: every mkdtemp / TemporaryDirectory / tmp_path in a test lands inside it,
# and it is deleted when the run ends, pass or fail.
_RUN_TMP = tempfile.mkdtemp(prefix="agpytest-")
tempfile.tempdir = _RUN_TMP


def _drop_run_tmp():
    # pytest_unconfigure cleared it and multiprocessing took its own folder; a late thread may have left a stray one
    try:
        if not any(n.startswith("pymp-") for n in os.listdir(_RUN_TMP)):
            shutil.rmtree(_RUN_TMP, ignore_errors=True)
    except OSError:
        pass


atexit.register(_drop_run_tmp)      # registered this early so it runs after multiprocessing's own exit hook

# A throwaway home for the whole run, set HERE, before any test file imports autogod_code: config.HOME, the prompt
# history path, the timing log and others are worked out once at import, so a test that sets AUTOGOD_HOME later is
# already too late for them. Without this the suite wrote test prompts into the real ~/.autogod/prompt_history.jsonl,
# a starter vault into ~/AUTOGOD, and chats, jobs and a config into ~/.autogod.
_RUN_HOME = os.path.join(_RUN_TMP, "home")
os.makedirs(os.path.join(_RUN_HOME, ".autogod"))
for _k, _v in {"HOME": _RUN_HOME, "USERPROFILE": _RUN_HOME, "AUTOGOD_HOME": os.path.join(_RUN_HOME, ".autogod"),
               "XDG_CONFIG_HOME": os.path.join(_RUN_HOME, ".config"), "XDG_CACHE_HOME": os.path.join(_RUN_HOME, ".cache"),
               "XDG_DATA_HOME": os.path.join(_RUN_HOME, ".local", "share"),
               "XDG_STATE_HOME": os.path.join(_RUN_HOME, ".local", "state")}.items():
    os.environ[_k] = _v
os.environ.pop("AUTOGOD_CONFIG", None)          # their real config file, if the shell that ran pytest names one


def _unlock(func, path, _exc):
    """rmtree helper: test repos leave read-only files, so clear the flag and retry once; give up quietly otherwise."""
    try:
        os.chmod(path, 0o700)
        func(path)
    except OSError:
        pass


def pytest_unconfigure(config):
    tempfile.tempdir = None
    # multiprocessing keeps its own pymp-* folder in here and removes it itself when Python exits; deleting it first
    # made every run end in a FileNotFoundError traceback. Leave it, and drop the then-empty run folder at exit.
    for name in os.listdir(_RUN_TMP):
        path = os.path.join(_RUN_TMP, name)
        if name.startswith("pymp-"):
            continue
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path, onerror=_unlock)
        else:
            try:
                os.unlink(path)
            except OSError:
                pass


@pytest.fixture
def run_immediate():
    """Run a fully mocked coroutine without creating a Windows event loop."""
    def run(coroutine):
        try:
            coroutine.send(None)
        except StopIteration as done:
            return done.value
        finally:
            coroutine.close()
        pytest.fail("The coroutine suspended; mock its I/O before running it here.")

    return run


@pytest.fixture(autouse=True)
def _no_real_cli(monkeypatch):
    """Never start the real claude / codex CLI from a test. Mounting the app probes every seat, and a cloud seat's
    probe ran `claude auth status` / `codex login status` for real (each wrote files into the home folder). The fake
    answers "logged in" at once; a test that cares patches catalog._run or catalog.detect itself."""
    import subprocess

    from autogod_code import catalog

    def fake(cmd):
        return subprocess.CompletedProcess(cmd, 0, '{"loggedIn": true}', "")

    monkeypatch.setattr(catalog, "_run", fake)
    catalog.forget()


@pytest.fixture(autouse=True)
def _no_real_sound(monkeypatch):
    """Never open the real mic or speaker from a test. /voice starts a sound process of its own once its packages are
    installed, and a test that only wanted the /voice screen opened this machine's mic. So /voice takes
    turns in tests unless one hands Duplex its own fake, and the real process cannot be started at all."""
    from autogod_code import voiceio
    from autogod_code.ui import duplex
    monkeypatch.setattr(duplex, "missing", lambda: "off in tests")

    start = voiceio.VoiceIO.start

    def guarded(self):
        if "autogod_code.voiceio" in self.cmd:           # a test's own stand-in process is fine
            raise AssertionError("a test tried to open the real mic and speaker")
        start(self)
    monkeypatch.setattr(voiceio.VoiceIO, "start", guarded)


@pytest.fixture(autouse=True)
def _no_real_caption_bar(monkeypatch):
    """Never put the /voice caption bar on this machine's screen from a test."""
    from autogod_code.ui import capbar
    monkeypatch.setattr(capbar, "possible", lambda: False)

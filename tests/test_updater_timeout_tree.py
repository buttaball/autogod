import sys
import time

from autogod_code import updater


def test_run_timeout_stops_the_whole_tree():
    """A timed-out update must not hang on a child that still holds its output open."""
    child = "import time; time.sleep(4)"
    parent = f"import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', {child!r}]); time.sleep(4)"
    t0 = time.time()
    ok, out = updater.run([sys.executable, "-c", parent], timeout=0.5)
    assert not ok
    assert "took longer than" in out
    assert "failed" not in out
    assert time.time() - t0 < 2.5


def test_run_still_reports_output_and_exit_code():
    assert updater.run([sys.executable, "-c", "print('hi')"]) == (True, "hi")
    ok, out = updater.run([sys.executable, "-c", "import sys; sys.exit(3)"])
    assert not ok and "code 3" in out

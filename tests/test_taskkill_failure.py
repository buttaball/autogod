from subprocess import CompletedProcess
from unittest.mock import Mock

from autogod_code import jobs, tools


def test_windows_taskkill_failure_falls_back_to_process_kill(monkeypatch):
    process = Mock(pid=123, returncode=None)
    fake_sys = Mock(platform="win32")
    fake_subprocess = Mock()
    fake_subprocess.run.return_value = CompletedProcess([], 1)
    monkeypatch.setattr(jobs, "sys", fake_sys)
    monkeypatch.setattr(jobs, "subprocess", fake_subprocess)

    jobs.kill(process)

    process.kill.assert_called_once()

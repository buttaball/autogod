"""The local model cookbook (cookbook.py): what a machine can run, the saved scan, the report lines. The scan itself
is faked: no nvidia-smi is run and nothing is read from this computer."""
import json
import subprocess

import pytest

from autogod_code import cookbook as cb

B125, B35, B27 = cb.MODELS


def machine(vram=0.0, ram=0.0, disk=0.0, gpus=None):
    return cb.Machine(gpus=gpus if gpus is not None else ([("GPU", vram)] if vram else []), ram_gb=ram,
                      disk_free_gb=disk, disk="/", cpu="cpu")


def test_sizes_are_parameters_times_bits_and_nothing_below_q3_exists():
    assert cb.size_gb(B27, 8.0) == pytest.approx(27e9 / cb.GIB)
    assert cb.size_gb(B125, 3.06) == pytest.approx(44.5, abs=0.1)
    assert all(q.startswith(("IQ3", "Q4", "Q5", "Q6", "Q8")) for q, _ in cb.QUANTS)
    assert [b for _, b in cb.QUANTS] == sorted(b for _, b in cb.QUANTS)          # smallest first: best() relies on it


def test_the_two_real_machines_come_out_as_they_run():
    """The reason RAM_SHARE is what it is (see cookbook.py): both run the 125B at IQ3_XXS, leaning on RAM."""
    for mc in (machine(vram=32, ram=32, disk=500), machine(vram=12, ram=64, disk=500)):
        p = cb.best(B125, mc)
        assert p is not None and (p.quant, p.where, p.speed) == ("IQ3_XXS", "in VRAM + RAM", "ok")


def test_a_model_that_fits_the_card_takes_the_biggest_quant_that_fits_and_is_fast():
    p = cb.best(B27, machine(vram=24, ram=32))
    assert p is not None and (p.where, p.speed) == ("in VRAM", "fast")
    assert p.size_gb <= 24 - cb.HEADROOM_GB
    bigger = [cb.size_gb(B27, b) for q, b in cb.QUANTS if cb.size_gb(B27, b) > p.size_gb]
    assert all(s > 24 - cb.HEADROOM_GB for s in bigger)                          # the next one up would not fit


def test_a_dense_model_past_its_card_is_slow_and_never_streamed_from_disk():
    p = cb.best(B27, machine(vram=8, ram=32, disk=2000))
    assert p is not None and (p.where, p.speed) == ("in VRAM + RAM", "slow")
    assert cb.best(B27, machine(vram=8, ram=4, disk=2000)) is None               # disk is not offered for it


def test_a_moe_can_stream_from_disk_and_then_takes_the_smallest_quant():
    p = cb.best(B125, machine(vram=8, ram=16, disk=400))
    assert p is not None and (p.quant, p.where, p.speed) == ("IQ3_XXS", "streamed from disk", "slow")
    assert cb.best(B125, machine(vram=8, ram=16, disk=10)) is None               # no room anywhere


def test_no_gpu_means_no_pick_even_with_plenty_of_ram():
    assert all(cb.best(m, machine(vram=0, ram=512, disk=4000)) is None for m in cb.MODELS)


def test_vram_is_the_biggest_single_card():
    assert machine(gpus=[("P100", 16.0), ("V100", 32.0), ("1660", 6.0)]).vram_gb == 32.0
    assert machine().vram_gb == 0.0


def test_report_under_the_floor_lists_no_models():
    rows = cb.report(cb.Machine(gpus=[("GTX 1660", 6.0)], ram_gb=16, disk_free_gb=100, disk="/",
                                problems=["RAM: nope"]))
    assert rows[0][1] == "head" and "GTX 1660 6 GB · 16 GB RAM · 100 GB free on /" == rows[0][0]
    assert [k for _, k, _ in rows] == ["head", "no", "note"]
    assert "8 GB of VRAM or more" in rows[1][0] and "This computer has 6 GB" in rows[1][0]
    assert rows[2][0] == "couldn't read RAM: nope"
    none = cb.report(cb.Machine())
    assert "no NVIDIA GPU" in none[0][0] and "This computer has none" in none[1][0]


def test_report_stars_the_biggest_model_that_is_not_slow():
    rows = cb.report(machine(vram=32, ram=32, disk=500))
    picks = [(text, p) for text, kind, p in rows if kind == "pick"]
    assert len(picks) == 3 and all(p is not None for _, p in picks)
    starred = [p for text, p in picks if text.startswith("★ ")]
    assert len(starred) == 1 and starred[0].model is B125                         # ok (not slow) and the biggest
    assert any("the best pick here: Qwen3.8 125B at IQ3_XXS" in text for text, kind, _ in rows if kind == "note")
    assert rows[-1][0].startswith("Sizes are parameters x bits per weight")


def test_report_says_when_a_model_does_not_fit():
    rows = cb.report(machine(vram=8, ram=4, disk=0))
    assert ("✕ Qwen3.8 125B  doesn't fit at Q3 or above  (Strata)", "no", None) in rows


def test_report_when_everything_is_slow_stars_the_biggest_that_runs():
    mc = machine(vram=8, ram=1, disk=1000)             # nothing fits the card or the RAM: the MoEs stream from disk
    picks = [p for _, kind, p in cb.report(mc) if kind == "pick"]
    assert picks and all(p.speed == "slow" for p in picks)
    top = [p for text, kind, p in cb.report(mc) if kind == "pick" and text.startswith("★ ")]
    assert len(top) == 1 and top[0].model is B125


def test_install_prompt_names_the_model_the_quant_and_the_place():
    p = cb.Pick(B35, "Q4_K_M", 19.8, "in VRAM + RAM", "ok")
    text = cb.install_prompt(p)
    assert "Install Qwen3.6 35B at Q4_K_M (about 20 GB)" in text and "runs VRAM + RAM," in text
    assert "never a spinning drive" in text and "Strata" in text


def test_a_scan_is_saved_and_read_back(tmp_path, monkeypatch):
    monkeypatch.setattr(cb.config, "HOME", tmp_path / "deep" / "home")           # the folder does not exist yet
    assert cb.saved() is None
    mc = cb.Machine(gpus=[("V100", 31.7)], ram_gb=31.2, disk_free_gb=412.5, disk="/", cpu="x86_64", problems=["p"])
    at = cb.save(mc)
    back = cb.saved()
    assert back is not None and back[1] == at
    assert back[0] == mc                                                          # tuples survive the JSON round trip
    assert not (tmp_path / "deep" / "home" / "cookbook.tmp").exists()            # written whole, then moved in


@pytest.mark.parametrize("body", ["", "not json", "[]", '{"at": 1}', '{"at": "x", "gpus": [], "ram_gb": 1, '
                                  '"disk_free_gb": 1, "disk": "/"}', '{"at": 1, "gpus": [[1]], "ram_gb": 1, '
                                  '"disk_free_gb": 1, "disk": "/"}'])
def test_a_broken_saved_scan_reads_as_none(tmp_path, monkeypatch, body):
    monkeypatch.setattr(cb.config, "HOME", tmp_path)
    (tmp_path / "cookbook.json").write_text(body, encoding="utf-8")
    assert cb.saved() is None


def _fake_scan(monkeypatch, run, ram=lambda: 64.0):
    monkeypatch.setattr(cb.subprocess, "run", run)
    monkeypatch.setattr(cb, "_ram_gb", ram)


def test_scan_reads_every_card_and_converts_mib_to_gib(monkeypatch):
    out = "Tesla V100-SXM2-32GB, 32768\nNVIDIA GeForce GTX 1660, 6144\n\nbroken line\nName, with comma, 8192\n"
    _fake_scan(monkeypatch, lambda *a, **k: subprocess.CompletedProcess(a, 0, out, ""))
    mc = cb.scan()
    assert mc.gpus == [("Tesla V100-SXM2-32GB", 32.0), ("NVIDIA GeForce GTX 1660", 6.0), ("Name, with comma", 8.0)]
    assert mc.ram_gb == 64.0 and mc.disk_free_gb > 0 and mc.disk and mc.problems == []


def test_scan_names_what_it_could_not_read_and_never_guesses(monkeypatch):
    def missing(*a, **k):
        raise FileNotFoundError("nvidia-smi")

    def no_ram():
        raise OSError("no MemTotal in /proc/meminfo")

    _fake_scan(monkeypatch, missing, no_ram)
    mc = cb.scan()
    assert mc.gpus == [] and mc.ram_gb == 0.0
    assert mc.problems == ["no NVIDIA GPU found (nvidia-smi isn't installed)", "RAM: no MemTotal in /proc/meminfo"]

    _fake_scan(monkeypatch, lambda *a, **k: subprocess.CompletedProcess(a, 9, "", "driver mismatch\n"))
    assert cb.scan().problems == ["nvidia-smi failed: driver mismatch"]

    def hung(*a, **k):
        raise subprocess.TimeoutExpired("nvidia-smi", 15)

    _fake_scan(monkeypatch, hung)
    assert cb.scan().problems[0].startswith("nvidia-smi: ")


def test_saved_file_is_plain_json(tmp_path, monkeypatch):
    monkeypatch.setattr(cb.config, "HOME", tmp_path)
    cb.save(machine(vram=12, ram=64, disk=100))
    d = json.loads((tmp_path / "cookbook.json").read_text(encoding="utf-8"))
    assert d["gpus"] == [["GPU", 12]] and set(d) == {"at", "gpus", "ram_gb", "disk_free_gb", "disk", "cpu", "problems"}

from scripts import preflight


def test_main_reports_failures_without_raising(monkeypatch, capsys):
    def boom():
        raise RuntimeError("down")

    monkeypatch.setattr(preflight, "CHECKS", [("good", lambda: "fine"), ("bad", boom)])
    assert preflight.main() == 1
    out = capsys.readouterr().out
    assert "OK    good: fine" in out and "FAIL  bad: RuntimeError: down" in out


def test_main_passes_when_all_checks_pass(monkeypatch):
    monkeypatch.setattr(preflight, "CHECKS", [("good", lambda: "fine")])
    assert preflight.main() == 0

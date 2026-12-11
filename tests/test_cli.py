from s4sync.cli import main


def test_demo_runs_the_whole_flow(tmp_path, capsys):
    assert main(["demo", "--store", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "1. First run (full load)" in out and "written    119" in out and "1 × missing BusinessPartnerFullName" in out
    assert "retries 1" in out and "written    2" in out
    assert "3. Same run again" in out and "watermark not moved" in out


def test_sync_without_key_is_a_usage_error(monkeypatch, capsys):
    monkeypatch.delenv("SAP_API_KEY", raising=False)
    assert main(["sync", "--store", "x"]) == 2
    assert "SAP_API_KEY" in capsys.readouterr().err


def test_status(tmp_path, capsys):
    main(["demo", "--store", str(tmp_path)])
    capsys.readouterr()
    assert main(["status", "--store", str(tmp_path)]) == 0
    assert "business_partner: 119 records, 1 rejected" in capsys.readouterr().out

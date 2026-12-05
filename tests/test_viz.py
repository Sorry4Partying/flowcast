import pytest

pytest.importorskip("matplotlib")

from flowcast.viz import millions, write_report  # noqa: E402


def test_millions_formatter():
    assert millions(1_420_000) == "1.42M"
    assert millions(25_000) == "25k"
    assert millions(900) == "900"


def test_report_writes_all_artifacts(tmp_path, session):
    paths = write_report(session, tmp_path, flex_pool=300_000, gif=False)
    names = {p.name for p in paths}
    assert {"network.png", "forecast.png", "products.png", "bottlenecks.png", "stress.png", "report.html"} <= names
    for p in paths:
        assert p.stat().st_size > 1000
    html = (tmp_path / "report.html").read_text()
    assert "Binding legs" in html and "synthetic volumes" in html and "M</div>" in html

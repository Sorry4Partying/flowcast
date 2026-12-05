import pytest

pytest.importorskip("matplotlib")

from flowcast.viz import write_report  # noqa: E402


def test_report_writes_all_artifacts(tmp_path, session):
    paths = write_report(session, tmp_path, flex_pool=100, gif=False)
    names = {p.name for p in paths}
    assert {"network.png", "forecast.png", "bottlenecks.png", "stress.png", "dashboard.html"} <= names
    for p in paths:
        assert p.stat().st_size > 1000
    html = (tmp_path / "dashboard.html").read_text()
    assert "Binding arcs" in html and "synthetic data" in html

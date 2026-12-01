"""Check the packaged browser entry is complete before declaring readiness."""

from agent_harness.app.assets import web_build_ready


def test_frontend_build_requires_all_referenced_assets(tmp_path):
    root = tmp_path / "dist"
    root.mkdir()
    (root / "index.html").write_text('<script src="/assets/app.js"></script>', encoding="utf-8")
    assert web_build_ready(root) is False
    (root / "assets").mkdir()
    (root / "assets" / "app.js").write_text("console.log('ready')", encoding="utf-8")
    assert web_build_ready(root) is True

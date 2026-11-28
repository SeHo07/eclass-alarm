import pytest


@pytest.fixture(autouse=True)
def _tmp_state(tmp_path, monkeypatch):
    import main
    monkeypatch.setattr(main, "STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(main, "CAPTCHA_WAIT", 2)  # 테스트가 오래 매달리지 않게

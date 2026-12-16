import os

from mediarenamer.__main__ import main
from mediarenamer.config import Settings


def test_demo_then_plan(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    main(["demo", "demo"])
    capsys.readouterr()
    main(["plan", "--inbox", "demo/inbox", "--movies", "demo/Movies", "--tv", "demo/TV"])
    out = capsys.readouterr().out
    assert "Dune (2021).mkv" in out
    assert "conflict: 2" in out  # Arrival 720p and 1080p, also already in the library
    assert "needs review: 1" in out  # the home video


def test_dotenv(tmp_path, monkeypatch):
    for var in ("MR_INBOX", "MR_MOVIES_DIR", "MR_TV_DIR", "MR_MEDIA_ROOT"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text('MR_INBOX="/x/inbox"  # comment\nMR_TV_DIR=/x/TV\n# MR_MOVIES_DIR=/nope\n')
    try:
        s = Settings.from_env()
        assert str(s.inbox) == "/x/inbox"
        assert str(s.tv_dir) == "/x/TV"
        assert str(s.movies_dir) == os.path.join("media", "Movies")
    finally:
        for var in ("MR_INBOX", "MR_TV_DIR"):
            os.environ.pop(var, None)

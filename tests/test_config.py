"""Settings lookup: the process environment first, then the env file."""

from __future__ import annotations

from dgz import config


def test_environment_wins_over_the_env_file(tmp_path, monkeypatch):
    env = tmp_path / "settings.env"
    env.write_text("DGZ_MODEL=from-file\n", encoding="utf-8")
    monkeypatch.setenv("DGZ_ENV_FILE", str(env))
    monkeypatch.setenv("DGZ_MODEL", "from-env")
    assert config.setting("DGZ_MODEL") == "from-env"
    monkeypatch.delenv("DGZ_MODEL")
    assert config.setting("DGZ_MODEL") == "from-file"


def test_default_env_file_is_dgz_env_in_the_working_directory(tmp_path, monkeypatch):
    monkeypatch.delenv("DGZ_ENV_FILE", raising=False)
    monkeypatch.delenv("DGZ_SLICE_TOKENS", raising=False)
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".dgz.env").write_text("DGZ_SLICE_TOKENS=1234\n", encoding="utf-8")
    assert config.env_file_path() == str(tmp_path / ".dgz.env")
    assert config.setting("DGZ_SLICE_TOKENS") == "1234"


def test_env_file_syntax(tmp_path, monkeypatch):
    env = tmp_path / "x.env"
    env.write_text(
        "# a comment\n"
        "\n"
        "export A=1\n"
        "B = 'two words'\n"
        'C="quoted"\n'
        "D=\n"
        "not a setting\n"
        "A=ignored-second-value\n",
        encoding="utf-8",
    )
    got = config.read_env_file(str(env))
    assert got == {"A": "1", "B": "two words", "C": "quoted", "D": ""}


def test_missing_env_file_is_empty_not_an_error(tmp_path, monkeypatch):
    monkeypatch.setenv("DGZ_ENV_FILE", str(tmp_path / "absent.env"))
    assert config.read_env_file() == {}
    assert config.setting("DGZ_NOT_SET_ANYWHERE", "fallback") == "fallback"


def test_empty_values_fall_through(tmp_path, monkeypatch):
    env = tmp_path / "x.env"
    env.write_text("GEMINI_API_KEY=\nGOOGLE_API_KEY=k2\n", encoding="utf-8")
    monkeypatch.setenv("DGZ_ENV_FILE", str(env))
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    assert config.first_setting("GEMINI_API_KEY", "GOOGLE_API_KEY") == "k2"

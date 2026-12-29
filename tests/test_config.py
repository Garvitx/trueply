import pytest

from trueply.config import ConfigError, load_config, load_keys

GOOD = "providers:\n  - {name: a, base_url: 'https://x.com/v1/', model: m, key_env: none}\n"


def load(tmp_path, text):
    (tmp_path / "config.yaml").write_text(text)
    return load_config(tmp_path)


def test_defaults_and_no_key(tmp_path):
    config = load(tmp_path, GOOD)
    assert config.llm.max_tokens_per_call == 6000 and config.llm.retries_on_bad_output == 2
    assert config.providers[0].key_env is None and config.providers[0].base_url == "https://x.com/v1"


def test_the_example_config_is_valid(tmp_path):
    from pathlib import Path
    (tmp_path / "config.yaml").write_bytes((Path(__file__).parents[1] / "config.example.yaml").read_bytes())
    assert load_config(tmp_path).apply.resume == "tailored"


@pytest.mark.parametrize("text, words", [
    ("providers: [", "not valid YAML"),
    ("", "providers: Field required"),
    ("providers: []", "at least 1"),
    (GOOD.replace("model: m", "modle: m"), "providers.1.modle"),
    (GOOD.replace("https://x.com/v1/", "x.com"), "full address"),
    (GOOD.replace("https://", "http://"), "https://"),
    (GOOD.replace("x.com", "x.com:80a"), "providers.1.base_url"),
    (GOOD + GOOD.split("\n")[1] + "\n", "both named a"),
    (GOOD.replace("key_env: none", "key_env: gsk_secret1"), "never the key itself"),
    (GOOD.replace("key_env: none", "params: {model: z}"), "cannot set model"),
    (GOOD + "llm: {max_tokens_per_call: 10}", "greater than or equal to 1000"),
])
def test_mistakes_are_explained(tmp_path, text, words):
    with pytest.raises(ConfigError) as caught:
        load(tmp_path, text)
    assert words in str(caught.value) and "gsk_secret1" not in str(caught.value)


def test_missing_file(tmp_path):
    with pytest.raises(ConfigError, match="There is no config.yaml"):
        load_config(tmp_path)


def test_files_in_another_encoding_are_explained(tmp_path):
    (tmp_path / "config.yaml").write_bytes(b"\xff\xfe\x00p")
    (tmp_path / ".env").write_bytes(b"K=\xff\xfe")
    for load in (load_config, load_keys):
        with pytest.raises(ConfigError, match="UTF-8"):
            load(tmp_path)


def test_env_file_wins_over_the_environment_and_empty_values_count_as_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("A_KEY", "from-shell")
    monkeypatch.delenv("B_KEY", raising=False)
    (tmp_path / ".env").write_text("A_KEY=' from-file '\nB_KEY=\n")
    keys = load_keys(tmp_path)
    assert keys["A_KEY"] == "from-file" and "B_KEY" not in keys

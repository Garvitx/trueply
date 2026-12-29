"""install.sh with stand-ins for the Mac's own programs."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]


@pytest.fixture
def mac(tmp_path):
    project, home, programs = tmp_path / "my project", tmp_path / "home", tmp_path / "bin"
    for folder in (project, home, programs):
        folder.mkdir()
    for name in ("install.sh", ".env.example"):
        shutil.copy(ROOT / name, project)
    (project / "config.yaml").write_text("providers:\n  - name: ollama\n    model: picked-by-install    # by RAM\n")

    def program(name, script):
        (programs / name).write_text(f"#!/bin/bash\necho \"{name} $*\" >> '{tmp_path}/calls'\n{script}\n")
        (programs / name).chmod(0o755)

    def run(ram, ollama=None, uv=True):
        program("sysctl", f"echo {ram * 1024**3}")
        if uv is None:  # keep the stand-ins of the last run
            pass
        elif uv:
            program("uv", f'if [ "$2" = dir ]; then [ "$3" = --bin ] && echo "{home}/.local/bin" || echo "{home}/tools"; fi')
            (home / "tools/trueply/bin").mkdir(parents=True, exist_ok=True)
            python = home / "tools/trueply/bin/python"
            python.write_text(f"#!/bin/bash\necho \"python $*\" >> '{tmp_path}/calls'\n")
            python.chmod(0o755)
        if ollama is not None:
            program("ollama", ollama)
        env = {"HOME": str(home), "PATH": f"{programs}:/usr/bin:/bin"}
        done = subprocess.run(["/bin/bash", project / "install.sh"], env=env, capture_output=True, text=True, timeout=30)
        calls = (tmp_path / "calls").read_text() if (tmp_path / "calls").exists() else ""
        return done, (project / "config.yaml").read_text(), calls
    run.home, run.project = home, project
    return run


@pytest.mark.parametrize("ram, model", [(8, "2b"), (16, "4b"), (24, "9b"), (32, "9b"), (64, "27b")])
def test_model_fits_the_ram(mac, ram, model):
    done, config, _ = mac(ram)
    assert done.returncode == 0, done.stderr
    assert f"model: qwen3.5-{model}-8k " in config and "picked-by-install" not in config
    assert f"{ram} GB" in done.stdout and "Ollama is not installed" in done.stdout
    assert not (mac.project / "config.yaml.bak").exists()


def test_model_is_downloaded_and_given_more_room(mac):
    done, _, calls = mac(16, ollama='[ "$1" = create ] && cat "$4" >> "$HOME/modelfile"; [ "$1" != show ]')
    assert "ollama pull qwen3.5:4b" in calls and "ollama create qwen3.5-4b-8k -f" in calls
    assert "Local model ready" in done.stdout
    assert (mac.home / "modelfile").read_text() == "FROM qwen3.5:4b\nPARAMETER num_ctx 8192\n"


def test_failure_to_set_up_the_model_is_shown(mac):
    done, _, _ = mac(16, ollama='[ "$1" != create ] || { echo "disk full"; exit 1; }')
    assert done.returncode == 1 and "It said: disk full" in done.stdout


def test_browser_is_installed(mac):
    assert "python -m playwright install chromium" in mac(16)[2]


def test_failed_browser_download_is_explained_and_the_rest_goes_on(mac):
    mac(16)
    (mac.home / "tools/trueply/bin/python").write_text("#!/bin/bash\necho Traceback; exit 1\n")
    done = mac(16, uv=None)[0]
    assert done.returncode == 0 and "browser could not be downloaded" in done.stdout and "Traceback" not in done.stdout and "still missing" in done.stdout


def test_ollama_not_running(mac):
    done, _, calls = mac(16, ollama="exit 1")
    assert done.returncode == 0 and "not running" in done.stdout and "pull" not in calls


def test_second_run_repeats_nothing_and_keeps_the_key(mac):
    mac(16)
    (mac.project / ".env").write_text("GROQ_API_KEY=mine\n")
    mac(16)
    assert (mac.home / ".zshrc").read_text().count(f'export PATH="{mac.home}/.local/bin:$PATH"') == 1
    assert (mac.project / ".env").read_text() == "GROQ_API_KEY=mine\n"
    assert os.stat(mac.project / ".env").st_mode & 0o777 == 0o600


def test_own_choice_of_model_is_kept(mac):
    path = mac.project / "config.yaml"
    path.write_text(path.read_text().replace("picked-by-install", "my-model"))
    done, config, calls = mac(16, ollama="true")
    assert "model: my-model" in config and "left Ollama alone" in done.stdout and "ollama" not in calls


def test_missing_uv_is_explained(mac):
    done, _, _ = mac(16, uv=False)
    assert done.returncode == 1 and "brew install uv" in done.stdout

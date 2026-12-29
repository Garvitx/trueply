"""install.sh with stand-ins for the programs of macOS and Linux."""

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
    (project / "config.example.yaml").write_text("providers:\n  - name: ollama\n    model: picked-by-install    # by RAM\n")

    def program(name, script):
        (programs / name).write_text(f"#!/bin/bash\necho \"{name} $*\" >> '{tmp_path}/calls'\n{script}\n")
        (programs / name).chmod(0o755)

    def run(ram, ollama=None, uv=True, system="Darwin", shell="/bin/zsh"):
        program("uname", f"echo {system}")
        program("sysctl", f"echo {ram * 1024**3}")
        program("awk", f"echo {ram}")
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
        env = {"HOME": str(home), "SHELL": shell, "PATH": f"{programs}:/usr/bin:/bin"}
        done = subprocess.run(["/bin/bash", project / "install.sh"], env=env, capture_output=True, text=True, timeout=30)
        calls = (tmp_path / "calls").read_text() if (tmp_path / "calls").exists() else ""
        config = project / "config.yaml"
        return done, config.read_text() if config.exists() else "", calls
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
    path.write_text((mac.project / "config.example.yaml").read_text().replace("picked-by-install", "my-model"))
    done, config, calls = mac(16, ollama="true")
    assert "model: my-model" in config and "left Ollama alone" in done.stdout and "ollama" not in calls


def test_missing_uv_is_explained(mac):
    done, _, _ = mac(16, uv=False)
    assert done.returncode == 1 and "brew install uv" in done.stdout


def test_settings_are_a_copy_that_updates_do_not_touch(mac):
    example = (mac.project / "config.example.yaml").read_text()
    assert mac(16)[1] != example and (mac.project / "config.example.yaml").read_text() == example
    assert "config.yaml" in (ROOT / ".gitignore").read_text().split()


# Linux

def test_linux_install(mac):
    done, config, calls = mac(16, system="Linux", shell="/bin/bash")
    assert done.returncode == 0, done.stderr
    assert "qwen3.5-4b-8k" in config and "16 GB" in done.stdout and "Done. Next:" in done.stdout and "nano" in done.stdout
    assert "sysctl" not in calls and "launch" in calls  # the browser is tried once, because libraries may be missing
    assert f'export PATH="{mac.home}/.local/bin:$PATH"' in (mac.home / ".bashrc").read_text() and not (mac.home / ".zshrc").exists()


@pytest.mark.parametrize("system, shell, startup, words", [
    ("Linux", "/usr/bin/zsh", ".zshrc", "export PATH="), ("Linux", "/usr/bin/fish", ".config/fish/config.fish", "fish_add_path"), ("Linux", "/bin/dash", ".profile", "export PATH="),
    ("Darwin", "/bin/bash", ".bash_profile", "export PATH="), ("Darwin", "", ".zshrc", "export PATH="),
])
def test_the_startup_file_of_each_shell(mac, system, shell, startup, words):
    for _ in range(2):
        assert mac(16, system=system, shell=shell)[0].returncode == 0
    assert (mac.home / startup).read_text().count(words) == 1


def test_missing_system_packages_on_linux_are_explained(mac):
    mac(16, system="Linux")
    python = mac.home / "tools/trueply/bin/python"
    python.write_text('#!/bin/bash\n[ "$1" = -m ] || { echo "libnss3.so: cannot open shared object file"; exit 1; }\n')
    done = mac(16, uv=None, system="Linux")[0]
    assert done.returncode == 0 and "does not start yet" in done.stdout and "still missing" in done.stdout and "cannot open" not in done.stdout
    assert f'sudo "{python}" -m playwright install-deps chromium' in done.stdout or "package manager" in done.stdout


def test_uv_hint_for_linux_and_other_systems_are_refused(mac):
    assert "astral.sh/uv/install.sh" in mac(16, uv=False, system="Linux")[0].stdout
    done = mac(16, system="FreeBSD")[0]
    assert done.returncode == 1 and "macOS and Linux" in done.stdout

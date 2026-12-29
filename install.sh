#!/bin/bash
# Installs the trueply command on macOS or Linux. Safe to run again at any time.
# Works with the old bash 3.2 that macOS ships.
set -euo pipefail
cd "$(dirname "$0")"

case "$(uname -s)" in
  Darwin) system=mac ;;
  Linux)  system=linux ;;
  *)      echo "Trueply runs on macOS and Linux. This is $(uname -s)."; exit 1 ;;
esac

# 1. The command itself. uv brings its own Python, so the one of the system does not matter.
if ! command -v uv >/dev/null 2>&1; then
  echo "First install uv, which manages Python. Then run this again:"
  if [ "$system" = mac ]; then
    echo "  brew install uv"
  else
    echo "  curl -LsSf https://astral.sh/uv/install.sh | sh"
    echo "Open a new terminal window after that, so that uv is found."
  fi
  exit 1
fi
uv tool install --quiet --force --python 3.13 --editable .
bin="$(uv tool dir --bin)"
python="$(uv tool dir)/trueply/bin/python"

# The browser that fills in the forms. It is separate from your own browser.
echo "Getting the browser for the forms. This can take a few minutes the first time."
log="$(mktemp)"
if ! "$python" -m playwright install chromium >"$log" 2>&1; then
  echo "The browser could not be downloaded. Check your internet connection or VPN, then run this again."
  echo "The details are in $log"
  browser_missing=yes
elif [ "$system" = linux ] && ! "$python" -c '
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    p.chromium.launch(channel="chromium").close()' >"$log" 2>&1; then
  # Linux may lack libraries that the browser needs. Only an administrator can add them.
  echo "The browser does not start yet. Most often some system packages are missing."
  if command -v apt-get >/dev/null 2>&1; then
    echo "Run this, then run the installer again:"
    echo "  sudo \"$python\" -m playwright install-deps chromium"
  else
    echo "Install Chromium with your package manager, which brings them along. Then run the installer again."
  fi
  echo "The details are in $log"
  browser_missing=yes
else
  rm "$log"
fi

# 2. Let the terminal find the command. It comes first in PATH, because macOS has an unrelated old tool
#    that is also called apply, like our short form.
line="export PATH=\"$bin:\$PATH\"  # so that the terminal finds trueply"
shell="${SHELL:-}"
case "${shell##*/}" in
  zsh)  startup="${ZDOTDIR:-$HOME}/.zshrc" ;;
  fish) startup="${XDG_CONFIG_HOME:-$HOME/.config}/fish/config.fish"
        line="fish_add_path --global --move --prepend \"$bin\"  # so that the terminal finds trueply" ;;
  bash) if [ "$system" = linux ]; then startup="$HOME/.bashrc"
        elif [ -f "$HOME/.profile" ] && [ ! -f "$HOME/.bash_profile" ]; then startup="$HOME/.profile"
        else startup="$HOME/.bash_profile"; fi ;;
  *)    if [ "$system" = mac ]; then startup="$HOME/.zshrc"; else startup="$HOME/.profile"; fi ;;
esac
if ! grep -qF "$line" "$startup" 2>/dev/null; then
  mkdir -p "$(dirname "$startup")"
  printf '\n%s\n' "$line" >> "$startup"
  echo "Added one line to $startup so that the terminal finds trueply."
fi

# 3. Your settings, and a place for the keys that only you can read.
[ -f config.yaml ] || cp config.example.yaml config.yaml
[ -f .env ] || cp .env.example .env
chmod 600 .env

# 4. A local model that uses at most about 40% of the memory, so a browser and other apps still fit.
if [ "$system" = mac ]; then
  ram=$(( $(sysctl -n hw.memsize) / 1073741824 ))
else
  ram="$(awk '/^MemTotal:/ {print int($2 / 1048576 + 0.5)}' /proc/meminfo)"
fi
if   [ "$ram" -ge 60 ]; then base="qwen3.5:27b"
elif [ "$ram" -ge 23 ]; then base="qwen3.5:9b"
elif [ "$ram" -ge 15 ]; then base="qwen3.5:4b"
else                         base="qwen3.5:2b"
fi
model="$(echo "$base" | tr ':' '-')-8k"  # our own copy, with room for long job pages
if grep -q "picked-by-install" config.yaml; then
  sed -i.bak "s/picked-by-install/$model/" config.yaml && rm config.yaml.bak
fi
echo "This computer has $ram GB of memory."

if ! grep -qE "^ *model: *$model( |$)" config.yaml; then
  echo "config.yaml uses a model you chose yourself, so I left Ollama alone."
elif ! command -v ollama >/dev/null 2>&1; then
  echo "Ollama is not installed. It is the backup for when the free cloud quota runs out."
  echo "Get it from https://ollama.com/download, start it once, then run this again."
elif ! ollama list >/dev/null 2>&1; then
  if [ "$system" = mac ]; then
    echo "Ollama is installed but not running. Open the Ollama app, then run this again."
  else
    echo "Ollama is installed but not running. Start it with: ollama serve   Then run this again in another window."
  fi
else
  ollama show "$base" >/dev/null 2>&1 || ollama pull "$base"
  file="$(mktemp)"
  printf 'FROM %s\nPARAMETER num_ctx 8192\n' "$base" > "$file"
  if ! problem="$(ollama create "$model" -f "$file" 2>&1)"; then
    echo "Ollama could not set up $model. It said: $problem"
    echo "Fix that, then run this again."
    exit 1
  fi
  rm "$file"
  echo "Local model ready: $model"
fi

echo
if [ "${browser_missing:-no}" = yes ]; then
  echo "Almost done. The browser for the forms is still missing, see above. After that:"
else
  echo "Done. Next:"
fi
if [ "$system" = mac ]; then edit="open -e"; else edit="nano"; fi
echo "  1. Put your Groq key in .env   ($edit \"$PWD/.env\")"
echo "  2. Open a new terminal window and run: trueply test-llm"
echo "  3. Create your profile: trueply web   (or: trueply setup resume.pdf)"

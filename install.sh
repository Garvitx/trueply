#!/bin/bash
# Installs the trueply command on a Mac. Safe to run again at any time.
# Works with the old bash 3.2 that macOS ships.
set -euo pipefail
cd "$(dirname "$0")"

# 1. The command itself. uv brings its own Python, because the one in macOS is too old.
if ! command -v uv >/dev/null 2>&1; then
  echo "First install uv, which manages Python. Then run this again:"
  echo "  brew install uv"
  exit 1
fi
uv tool install --quiet --force --python 3.13 --editable .
bin="$(uv tool dir --bin)"

# The browser that fills in the forms. It is separate from your own browser.
echo "Getting the browser for the forms. This can take a few minutes the first time."
log="$(mktemp)"
if "$(uv tool dir)/trueply/bin/python" -m playwright install chromium >"$log" 2>&1; then
  rm "$log"
else
  echo "The browser could not be downloaded. Check your internet connection or VPN, then run this again."
  echo "The details are in $log"
  browser_missing=yes
fi

# 2. Let the Terminal find the command. It comes first in PATH, so that the short form 'apply' is ours too
#    and not /usr/bin/apply, an unrelated old tool that macOS ships.
zshrc="${ZDOTDIR:-$HOME}/.zshrc"
line="export PATH=\"$bin:\$PATH\"  # so that Terminal finds trueply"
if ! grep -qF "$line" "$zshrc" 2>/dev/null; then
  printf '\n%s\n' "$line" >> "$zshrc"
  echo "Added one line to $zshrc so that Terminal finds trueply."
fi

# 3. A place for the keys, readable only by you.
[ -f .env ] || cp .env.example .env
chmod 600 .env

# 4. A local model that uses at most about 40% of this Mac's RAM, so a browser and other apps still fit.
ram=$(( $(sysctl -n hw.memsize) / 1073741824 ))
if   [ "$ram" -ge 60 ]; then base="qwen3.5:27b"
elif [ "$ram" -ge 23 ]; then base="qwen3.5:9b"
elif [ "$ram" -ge 15 ]; then base="qwen3.5:4b"
else                         base="qwen3.5:2b"
fi
model="$(echo "$base" | tr ':' '-')-8k"  # our own copy, with room for long job pages
if grep -q "picked-by-install" config.yaml; then
  sed -i.bak "s/picked-by-install/$model/" config.yaml && rm config.yaml.bak
fi
echo "This Mac has $ram GB of RAM."

if ! grep -qE "^ *model: *$model( |$)" config.yaml; then
  echo "config.yaml uses a model you chose yourself, so I left Ollama alone."
elif ! command -v ollama >/dev/null 2>&1; then
  echo "Ollama is not installed. It is the backup for when the free cloud quota runs out."
  echo "Get it from https://ollama.com/download, open it once, then run this again."
elif ! ollama list >/dev/null 2>&1; then
  echo "Ollama is installed but not running. Open the Ollama app, then run this again."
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
echo "  1. Put your Groq key in .env   (open -e .env)"
echo "  2. Open a new terminal window and run: trueply test-llm"
echo "  3. Create your profile: trueply web   (or: trueply setup resume.pdf)"

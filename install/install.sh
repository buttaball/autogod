#!/bin/sh
# AUTOGOD installer for Linux and macOS. Run it again any time to update.
#   curl -fsSL https://raw.githubusercontent.com/jackdavisonpowell-eng/autogod/main/install/install.sh | sh
# It installs into its own folder (~/.local/share/autogod) and puts one command, `autogod`, in ~/.local/bin.
# Nothing else on your machine is touched. Uninstall: rm -rf ~/.local/share/autogod ~/.local/bin/autogod
set -eu

REPO="${AUTOGOD_REPO:-https://github.com/jackdavisonpowell-eng/autogod}"
REF="${AUTOGOD_REF:-v1.0.2}"
HOME_DIR="${AUTOGOD_INSTALL_DIR:-$HOME/.local/share/autogod}"
BIN_DIR="${AUTOGOD_BIN_DIR:-$HOME/.local/bin}"

say() { printf '\033[38;5;153m%s\033[0m\n' "$*"; }
die() { printf '\033[31merror:\033[0m %s\n' "$*" >&2; exit 1; }

PY=""
for c in python3.13 python3.12 python3.11 python3.10 python3; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
    PY="$c"; break
  fi
done
[ -n "$PY" ] || die "AUTOGOD needs Python 3.10 or newer. Install it (python.org, or your package manager) and run this again."
"$PY" -c 'import venv' 2>/dev/null || die "Python's venv module is missing. On Debian/Ubuntu: sudo apt install python3-venv"
command -v git >/dev/null 2>&1 || die "git is needed. Install git and run this again."

say "AUTOGOD: installing with $("$PY" --version) into $HOME_DIR"
[ -x "$HOME_DIR/venv/bin/python" ] || "$PY" -m venv "$HOME_DIR/venv"
"$HOME_DIR/venv/bin/python" -m pip install --quiet --upgrade pip
"$HOME_DIR/venv/bin/python" -m pip install --quiet --upgrade --force-reinstall --no-deps "git+$REPO@$REF"
"$HOME_DIR/venv/bin/python" -m pip install --quiet "git+$REPO@$REF"

mkdir -p "$BIN_DIR"
ln -sf "$HOME_DIR/venv/bin/autogod" "$BIN_DIR/autogod"

VER="$("$BIN_DIR/autogod" --version 2>/dev/null || echo '?')"
say "AUTOGOD $VER is installed."
case ":$PATH:" in
  *":$BIN_DIR:"*) say "Open a folder and type: autogod" ;;
  *) say "Add $BIN_DIR to your PATH (e.g. echo 'export PATH=\"$BIN_DIR:\$PATH\"' >> ~/.profile), then type: autogod" ;;
esac
say "First run writes ~/.autogod/config.yaml. Point a seat at your model server (llama.cpp, Ollama, vLLM, LM Studio...)."

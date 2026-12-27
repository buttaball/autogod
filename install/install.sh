#!/bin/sh
# AUTOGOD installer for Linux and macOS. Run it again any time to update.
#   curl -fsSL https://raw.githubusercontent.com/buttaball/autogod/main/install/install.sh | sh
# It installs into its own folder (~/.local/share/autogod) and puts one command, `autogod`, in ~/.local/bin.
# If that folder is not on your PATH, it adds one line to your shell's startup file, and says so.
# Nothing else on your machine is touched. Uninstall: rm -rf ~/.local/share/autogod ~/.local/bin/autogod
set -eu

REPO="${AUTOGOD_REPO:-https://github.com/buttaball/autogod}"
REF="${AUTOGOD_REF:-v1.1.1}"
HOME_DIR="${AUTOGOD_INSTALL_DIR:-$HOME/.local/share/autogod}"
BIN_DIR="${AUTOGOD_BIN_DIR:-$HOME/.local/bin}"

say() { printf '\033[38;5;153m%s\033[0m\n' "$*"; }
die() { printf '\033[31merror:\033[0m %s\n' "$*" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }

# Everything that is missing, in one go, with one line to paste.
PY=""
for c in python3.14 python3.13 python3.12 python3.11 python3 "$HOME/.local/bin/python3.13"; do
  if have "$c" && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then PY="$c"; break; fi
done
missing=""; apt=""; dnf=""; pac=""; zyp=""; brew=""
if [ -z "$PY" ]; then
  missing="Python 3.11 or newer"; apt="python3 python3-venv"; dnf="python3"; pac="python"; zyp="python313"; brew="python"
  if have apt-get && have python3; then        # an older Ubuntu or Debian: its python3 is too old, a newer one may sit beside it
    apt=""
    for v in 3.13 3.12 3.11; do
      if apt-cache show "python$v-venv" >/dev/null 2>&1; then apt="python$v python$v-venv"; break; fi
    done
    [ -n "$apt" ] || die "AUTOGOD needs Python 3.11 or newer. This system has $(python3 -V 2>&1 | cut -d' ' -f2) and apt has nothing newer. Install uv (https://docs.astral.sh/uv/), run: uv python install 3.13   then run this again."
  fi
elif ! "$PY" -c 'import venv, ensurepip' 2>/dev/null; then     # Debian and Ubuntu ship Python without these
  missing="Python's venv module"; apt="$("$PY" -c 'import sys; print("python%d.%d-venv" % sys.version_info[:2])')"; dnf="python3"; pac="python"; zyp="python3"
fi
if ! have git || { [ "$(uname)" = Darwin ] && ! xcode-select -p >/dev/null 2>&1; }; then
  missing="${missing:+$missing and }git"; apt="$apt git"; dnf="$dnf git"; pac="$pac git"; zyp="$zyp git"; brew="$brew git"
fi
if [ -n "$missing" ]; then
  if have apt-get; then fix="sudo apt update && sudo apt install -y $apt"
  elif have dnf; then fix="sudo dnf install -y $dnf"
  elif have pacman; then fix="sudo pacman -S --needed $pac"
  elif have zypper; then fix="sudo zypper install -y $zyp"
  elif have brew; then fix="brew install $brew"
  elif [ "$(uname)" = Darwin ]; then fix="xcode-select --install     (gives you git), and get Python from https://www.python.org/downloads/"
  else fix="install them with your package manager"; fi
  printf '\033[31mAlmost.\033[0m AUTOGOD needs %s first. Paste this, then run the installer again:\n\n  %s\n\n' "$missing" "$(echo "$fix" | tr -s ' ')" >&2
  exit 1
fi

say "AUTOGOD: installing with $("$PY" --version) into $HOME_DIR (about a minute)"
VPY="$HOME_DIR/venv/bin/python"
# A venv an earlier try left half made has no pip: start that folder over.
"$VPY" -m pip --version >/dev/null 2>&1 || { rm -rf "$HOME_DIR/venv"; "$PY" -m venv "$HOME_DIR/venv"; }
"$VPY" -m pip install --quiet --upgrade pip
"$VPY" -m pip install --quiet --upgrade --force-reinstall --no-deps "git+$REPO@$REF"
"$VPY" -m pip install --quiet "git+$REPO@$REF"

mkdir -p "$BIN_DIR"
ln -sf "$HOME_DIR/venv/bin/autogod" "$BIN_DIR/autogod"
VER="$("$BIN_DIR/autogod" --version)" || die "it installed, but it does not start. Please open an issue with the lines above: $REPO/issues"
say "AUTOGOD $VER is installed."

case ":$PATH:" in
  *":$BIN_DIR:"*) say "Open a project folder and type: autogod" ;;
  *)
    line="export PATH=\"$BIN_DIR:\$PATH\""
    case "${SHELL:-}" in
      */zsh) rc="$HOME/.zshrc" ;;
      */fish) rc="$HOME/.config/fish/conf.d/autogod.fish"; line="fish_add_path \"$BIN_DIR\""; mkdir -p "$HOME/.config/fish/conf.d" ;;
      */bash) if [ "$(uname)" = Darwin ]; then rc="$HOME/.bash_profile"; else rc="$HOME/.bashrc"; fi ;;
      *) rc="$HOME/.profile" ;;
    esac
    grep -qsF "$line" "$rc" || printf '\n# AUTOGOD\n%s\n' "$line" >> "$rc"
    say "Added $BIN_DIR to your PATH in $rc."
    say "Open a new terminal in a project folder and type: autogod"
    say "Or right here, right now: $BIN_DIR/autogod" ;;
esac
say "No model yet? AUTOGOD helps you get one when it opens."

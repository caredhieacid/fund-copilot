#!/usr/bin/env bash
set -euo pipefail

# pwd -P resolves symlinks so invoking install.sh through ~/.claude/skills/...
# cannot make SOURCE and TARGET look different while being the same directory.
SOURCE="$(cd "$(dirname "$0")" && pwd -P)"
TARGET="$HOME/.agents/skills/fund-copilot"

# User-owned files that must survive reinstalls/updates. watchlist.csv is the
# user's personal Alipay pool (gitignored — personal holdings never enter git).
USER_FILES=("config.yaml" "watchlist.csv")

mkdir -p "$HOME/.agents/skills"
if [[ "$SOURCE" != "$TARGET" ]]; then
  mkdir -p "$TARGET"
  if command -v rsync >/dev/null 2>&1; then
    rsync -a --delete \
      --exclude '.venv' \
      --exclude 'cache/' \
      --exclude 'config.yaml' \
      --exclude 'watchlist.csv' \
      "$SOURCE/" "$TARGET/"
  else
    BACKUP="$(mktemp -d)"
    for file in "${USER_FILES[@]}"; do
      if [[ -f "$TARGET/$file" ]]; then
        mkdir -p "$BACKUP/$(dirname "$file")"
        cp "$TARGET/$file" "$BACKUP/$file"
      fi
    done
    rm -rf "$TARGET"
    mkdir -p "$TARGET"
    cp -R "$SOURCE/." "$TARGET/"
    rm -rf "$TARGET/.venv"
    find "$TARGET/cache" -name '*.pkl' -delete 2>/dev/null || true
    # Never ship the source checkout's own config.yaml: without a user backup
    # to restore, drop it so setup.sh reseeds from config.example.yaml.
    if [[ ! -f "$BACKUP/config.yaml" ]]; then
      rm -f "$TARGET/config.yaml"
    fi
    for file in "${USER_FILES[@]}"; do
      if [[ -f "$BACKUP/$file" ]]; then
        mkdir -p "$TARGET/$(dirname "$file")"
        cp "$BACKUP/$file" "$TARGET/$file"
      fi
    done
    rm -rf "$BACKUP"
  fi
fi

cd "$TARGET"
./setup.sh

# Make the same install visible to Claude Code (personal skills live in ~/.claude/skills).
CLAUDE_LINK="$HOME/.claude/skills/fund-copilot"
mkdir -p "$HOME/.claude/skills"
# ln -sfn cannot replace a real directory (it would nest the link inside it);
# a stale manually-copied skill dir must be removed first.
if [[ -e "$CLAUDE_LINK" && ! -L "$CLAUDE_LINK" ]]; then
  rm -rf "$CLAUDE_LINK"
fi
ln -sfn "$TARGET" "$CLAUDE_LINK"

echo "Skill 路径：$TARGET"
echo "Claude Code 链接：$HOME/.claude/skills/fund-copilot"

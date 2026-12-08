#!/bin/bash
# Stable wrapper for tools/x86/kcbuild.py (the old copy lived in the pruned hermes scratch dir).
exec /home/deck/xnulinux-build/tools/venv/bin/python -I "/home/deck/Documents/Default Project/xnulinux/tools/x86/kcbuild.py" "$@"

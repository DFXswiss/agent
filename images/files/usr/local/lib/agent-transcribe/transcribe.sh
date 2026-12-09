#!/bin/bash
# The transcription of a Telegram voice message (ADR-835 section 3; agent_guest/transcribe.py runs it).
# Runs in a transient systemd unit with a dynamic user, no network and a private /tmp. stdin: the OGG/Opus audio;
# stdout: the transcript; exit 3: longer than MAX_SECONDS; any other non-zero exit: no transcript. Nothing is logged.
set -euo pipefail

: "${MAX_SECONDS:?}" "${THREADS:?}" "${ENGINE_DIR:?}"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cat >"$work/voice.oga"
opusdec --quiet --rate 16000 "$work/voice.oga" "$work/voice.wav" 2>/dev/null
seconds=$(python3 -I -c 'import sys, wave; w = wave.open(sys.argv[1]); print(w.getnframes() // w.getframerate())' \
  "$work/voice.wav" 2>/dev/null)
[ "$seconds" -le "$MAX_SECONDS" ] || exit 3
"$ENGINE_DIR/whisper-cli" -m "$ENGINE_DIR/ggml-small.bin" -l auto -t "$THREADS" -nt -np -f "$work/voice.wav" 2>/dev/null

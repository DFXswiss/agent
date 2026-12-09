#!/bin/bash
# The transcription of a Telegram voice message (ADR-835 section 3; agent_guest/transcribe.py runs it).
# Runs in a transient systemd unit with a dynamic user, no network, a private /tmp and a bound on the size of every file
# it writes (LimitFSIZE). stdin: the Ogg audio of the voice message; stdout: the transcript; exit 3: longer than
# MAX_SECONDS; any other non-zero exit: no transcript. Nothing is logged.
# Exit 3 is this script's own answer to its two length checks and nothing else's: every child ends with `|| exit 1`
# (whisper-cli 1.9.6 itself exits 3 when its model is not found or its context cannot be set up), and a length that is
# no whole number is exit 1, never a comparison that fails into exit 3.
set -euo pipefail

: "${MAX_SECONDS:?}" "${THREADS:?}" "${ENGINE_DIR:?}" "${OGG_READER:?}"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cat >"$work/voice.oga"
# The length before anything is decoded: the granule position of the valid last Ogg page (header, length and CRC
# checked; agent_guest/ogg.py), so a long voice message is refused without writing its decoded audio.
seconds=$(python3 -I "$OGG_READER" "$work/voice.oga" 2>/dev/null) || exit 1
[[ $seconds =~ ^[0-9]+$ ]] || exit 1
[ "$seconds" -le "$MAX_SECONDS" ] || exit 3
opusdec --quiet --rate 16000 "$work/voice.oga" "$work/voice.wav" 2>/dev/null || exit 1
# The decoded length again: the granule position is the sender's word; LimitFSIZE bounds the WAV meanwhile.
seconds=$(python3 -I -c 'import sys, wave; w = wave.open(sys.argv[1]); print(w.getnframes() // w.getframerate())' \
  "$work/voice.wav" 2>/dev/null) || exit 1
[[ $seconds =~ ^[0-9]+$ ]] || exit 1
[ "$seconds" -le "$MAX_SECONDS" ] || exit 3
"$ENGINE_DIR/whisper-cli" -m "$ENGINE_DIR/ggml-small.bin" -l auto -t "$THREADS" -nt -np -f "$work/voice.wav" \
  2>/dev/null || exit 1

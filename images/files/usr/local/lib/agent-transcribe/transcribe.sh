#!/bin/bash
# The transcription of a Telegram voice message (ADR-835 section 3; agent_guest/transcribe.py runs it).
# Runs in a transient systemd unit with a dynamic user, no network, a private /tmp and a bound on the size of every file
# it writes (LimitFSIZE). stdin: the Ogg audio of the voice message; stdout: the transcript; exit 3: longer than
# MAX_SECONDS; any other non-zero exit: no transcript. Nothing is logged.
set -euo pipefail

: "${MAX_SECONDS:?}" "${THREADS:?}" "${ENGINE_DIR:?}"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cat >"$work/voice.oga"
# The length before anything is decoded: the granule position of the last Ogg page counts samples at 48 kHz (the rate
# of every Telegram voice message), so a long voice message is refused without writing its decoded audio.
seconds=$(python3 -I -c '
import struct, sys
data = open(sys.argv[1], "rb").read()
page = data.rfind(b"OggS")
if page < 0 or len(data) < page + 14:
    sys.exit(2)
print(max(struct.unpack_from("<q", data, page + 6)[0], 0) // 48000)
' "$work/voice.oga" 2>/dev/null)
[ "$seconds" -le "$MAX_SECONDS" ] || exit 3
opusdec --quiet --rate 16000 "$work/voice.oga" "$work/voice.wav" 2>/dev/null
# The decoded length again: the granule position is the sender's word; LimitFSIZE bounds the WAV meanwhile.
seconds=$(python3 -I -c 'import sys, wave; w = wave.open(sys.argv[1]); print(w.getnframes() // w.getframerate())' \
  "$work/voice.wav" 2>/dev/null)
[ "$seconds" -le "$MAX_SECONDS" ] || exit 3
"$ENGINE_DIR/whisper-cli" -m "$ENGINE_DIR/ggml-small.bin" -l auto -t "$THREADS" -nt -np -f "$work/voice.wav" 2>/dev/null

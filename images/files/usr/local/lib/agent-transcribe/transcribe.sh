#!/bin/bash
# The transcription of a Telegram voice message (ADR-835 section 3; agent_guest/transcribe.py runs it).
# Runs in a transient systemd unit with a dynamic user, no network, a private work directory in RAM (TMPDIR, where
# mktemp puts its files) and a bound on the size of every file it writes (LimitFSIZE). stdin: the Ogg audio of the
# voice message; stdout: the transcript. Nothing is logged.
# Exit TOO_LONG (3): longer than MAX_SECONDS, by the Ogg data, by the decoded length, or because the decoder's WAV grew
# past LimitFSIZE (SIGXFSZ). Exit NO_TRANSCRIPT (65, EX_DATAERR): this audio has no transcript - the Ogg reader, the
# decoder, the WAV reader or the engine failed on it (whisper-cli 1.9.6 exits 10 or 11 for audio it cannot read or
# process), a length is no whole number, or the engine printed nothing; no child's code passes through. Exit
# UNAVAILABLE (69, EX_UNAVAILABLE): the image is broken, not the audio - a child could not be run (status 126: not
# executable, 127: not found) or the engine could not load its model or set up its context (whisper-cli exits 3). Exit
# KILLED (75, EX_TEMPFAIL): a child - the Ogg reader, the decoder, the WAV reader or the engine - was killed (SIGKILL:
# the kernel's out-of-memory killer, also one of the whole VM). Neither 69 nor 75 is a verdict on the audio: the voice
# message is handed over again. Any other non-zero exit (the work directory, stdin) is a failure of the call, which
# agent_guest.transcribe keeps apart from these, as it keeps apart what systemd-run exits itself (1 when the unit does
# not start).
set -euo pipefail

readonly TOO_LONG=3 NO_TRANSCRIPT=65 UNAVAILABLE=69 KILLED=75
readonly SIGKILL_STATUS=137 # 128 + 9: the status of a child killed by SIGKILL
readonly SIGXFSZ_STATUS=153 # 128 + 25: the status of a child that wrote past LimitFSIZE
readonly NOT_EXECUTABLE=126 NOT_FOUND=127 # the shell's status for a child it could not run
readonly ENGINE_NO_MODEL=3 # whisper-cli 1.9.6: the model could not be loaded or the context not set up

# The end of the script for a child that failed with status $1: KILLED for SIGKILL, UNAVAILABLE for a child that could
# not be run, else NO_TRANSCRIPT.
failed() {
  [ "$1" -ne "$SIGKILL_STATUS" ] || exit "$KILLED"
  [ "$1" -ne "$NOT_EXECUTABLE" ] && [ "$1" -ne "$NOT_FOUND" ] || exit "$UNAVAILABLE"
  exit "$NO_TRANSCRIPT"
}

# The end of the script for an engine that failed with status $1: UNAVAILABLE when it could not load its model, else
# as failed.
engine_failed() {
  [ "$1" -ne "$ENGINE_NO_MODEL" ] || exit "$UNAVAILABLE"
  failed "$1"
}

# The end of the script for a decoder that failed with status $1: TOO_LONG when its WAV grew past LimitFSIZE (SIGXFSZ:
# only audio longer than MAX_SECONDS decodes that large, whatever length its Ogg data claimed), else as failed.
decoder_failed() {
  [ "$1" -ne "$SIGXFSZ_STATUS" ] || exit "$TOO_LONG"
  failed "$1"
}

: "${MAX_SECONDS:?}" "${THREADS:?}" "${ENGINE_DIR:?}" "${OGG_READER:?}"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cat >"$work/voice.oga"
# The length before anything is decoded: the granule position of the valid last Ogg page (header, length and CRC
# checked; agent_guest/ogg.py), so a long voice message is refused without writing its decoded audio.
seconds=$(python3 -I "$OGG_READER" "$work/voice.oga" 2>/dev/null) || failed $?
[[ $seconds =~ ^[0-9]+$ ]] || exit "$NO_TRANSCRIPT"
[ "$seconds" -le "$MAX_SECONDS" ] || exit "$TOO_LONG"
# --force-stereo: a mono or stereo stream decodes to two channels and a stream of channel mapping family 1 (up to 8
# channels) is mixed down to two, so the WAV of MAX_SECONDS fits LimitFSIZE (agent_guest.transcribe.FILE_SIZE_MAX); a
# stream of family 255 (discrete channels) is refused by the decoder: no transcript.
opusdec --quiet --force-stereo --rate 16000 "$work/voice.oga" "$work/voice.wav" 2>/dev/null || decoder_failed $?
# The decoded length again: the granule position is the sender's word; LimitFSIZE bounds the WAV meanwhile.
seconds=$(python3 -I -c 'import sys, wave; w = wave.open(sys.argv[1]); print(w.getnframes() // w.getframerate())' \
  "$work/voice.wav" 2>/dev/null) || failed $?
[[ $seconds =~ ^[0-9]+$ ]] || exit "$NO_TRANSCRIPT"
[ "$seconds" -le "$MAX_SECONDS" ] || exit "$TOO_LONG"
"$ENGINE_DIR/whisper-cli" -m "$ENGINE_DIR/ggml-small.bin" -l auto -t "$THREADS" -nt -np -f "$work/voice.wav" \
  >"$work/transcript.txt" 2>/dev/null || engine_failed $?
grep -q '[^[:space:]]' "$work/transcript.txt" || exit "$NO_TRANSCRIPT"
cat "$work/transcript.txt"

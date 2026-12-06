#!/usr/bin/env bash
# Regenerates the media samples in this folder: 0.5 s of a 440 Hz tone in every audio and video
# format PoundSad accepts (config.SUPPORTED_MEDIA_EXTS), video ones with a tiny picture. They are
# committed because the Windows/macOS CI jobs have only the ffmpeg built by
# packaging/desktop/build_ffmpeg.py, which has no video encoders (tests/test_ffmpeg_build.py
# decodes them with it). Needs an ffmpeg with libx264, libvpx, libtheora, libopus, libmp3lame.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
A=(-f lavfi -i "sine=frequency=440:sample_rate=44100:duration=0.5")
V=(-f lavfi -i "testsrc=size=64x48:rate=25:duration=0.5")
mk() {   # mk <file> <args...>
    local out=$1; shift
    ffmpeg -nostdin -v error -y "$@" -map_metadata -1 -fflags +bitexact -flags:v +bitexact \
        -flags:a +bitexact "$out"
}
# audio
mk tone.mp3  "${A[@]}" -c:a libmp3lame -b:a 64k
mk tone.wav  "${A[@]}" -c:a pcm_s16le
mk tone.ogg  "${A[@]}" -c:a libvorbis
mk tone.oga  "${A[@]}" -c:a flac -f ogg
mk tone.opus "${A[@]}" -c:a libopus -b:a 32k
mk tone.flac "${A[@]}" -c:a flac
mk tone.m4a  "${A[@]}" -c:a aac -b:a 64k
mk tone.aac  "${A[@]}" -c:a aac -b:a 64k -f adts
mk tone.weba "${A[@]}" -c:a libopus -b:a 32k -f webm
mk tone.wma  "${A[@]}" -c:a wmav2 -b:a 64k
mk tone.aiff "${A[@]}" -c:a pcm_s16be
mk tone.mka  "${A[@]}" -c:a eac3 -b:a 64k
mk tone.ac3  "${A[@]}" -c:a ac3 -b:a 64k
# video (the picture is never decoded by the app: -vn)
mk clip.mp4  "${V[@]}" "${A[@]}" -c:v libx264 -pix_fmt yuv420p -c:a aac -b:a 64k -shortest
mk clip.mkv  "${V[@]}" "${A[@]}" -c:v libvpx-vp9 -deadline realtime -c:a libopus -b:a 32k -shortest
mk clip.webm "${V[@]}" "${A[@]}" -c:v libvpx-vp9 -deadline realtime -c:a libopus -b:a 32k -shortest
mk clip.mov  "${V[@]}" "${A[@]}" -c:v mjpeg -c:a alac -shortest
mk clip.avi  "${V[@]}" "${A[@]}" -c:v mpeg4 -c:a libmp3lame -b:a 64k -shortest
mk clip.flv  "${V[@]}" "${A[@]}" -c:v flv -c:a aac -b:a 64k -shortest
mk clip.wmv  "${V[@]}" "${A[@]}" -c:v wmv2 -c:a wmav2 -b:a 64k -shortest
mk clip.3gp  -f lavfi -i "testsrc=size=128x96:rate=25:duration=0.5" "${A[@]}" -c:v h263 \
    -c:a aac -b:a 32k -ar 16000 -shortest
mk clip.ts   "${V[@]}" "${A[@]}" -c:v mpeg2video -c:a mp2 -b:a 64k -shortest
mk clip.m2ts "${V[@]}" "${A[@]}" -c:v libx264 -pix_fmt yuv420p -c:a ac3 -b:a 64k -shortest -f mpegts
mk clip.mpg  "${V[@]}" "${A[@]}" -c:v mpeg1video -c:a mp2 -b:a 64k -shortest
mk clip.ogv  "${V[@]}" "${A[@]}" -c:v libtheora -c:a libvorbis -shortest
ls -l

#!/usr/bin/env bash
# Build the redistributable speech converter from the two archives in this directory.
# Usage: bash build-speech-ffmpeg.sh TARGET SOURCE_DIR OUTPUT_DIR WORK_DIR
set -euo pipefail

target=$1
sources=$2
output=$3
work=$4
ffmpeg_archive=ffmpeg-9.0.3.tar.xz
lame_archive=lame_3.100.orig.tar.gz
ffmpeg_tree=ffmpeg-9.0.3
lame_tree=lame-3.100
jobs=${VORTOONE_FFMPEG_JOBS:-4}
target_options=(--disable-autodetect)
lame_options=(--disable-shared --enable-static --disable-frontend --disable-decoder --disable-nasm)
extension=

case "$target" in
  aarch64-apple-darwin|x86_64-apple-darwin)
    export MACOSX_DEPLOYMENT_TARGET=11.0
    ;;
  x86_64-unknown-linux-gnu|aarch64-unknown-linux-gnu)
    ;;
  x86_64-pc-windows-msvc)
    target_options+=(--target-os=mingw32 --arch=x86_64 --enable-cross-compile --extra-ldflags=-static)
    lame_options+=(--host=x86_64-w64-mingw32)
    if command -v cygpath >/dev/null; then
      # MSYS2 UCRT64 exposes its native binutils as ar, nm, ranlib, strip, and windres.
      export PATH="/ucrt64/bin:/usr/bin:$PATH"
      sources=$(cygpath -u "$sources")
      output=$(cygpath -u "$output")
      work=$(cygpath -u "$work")
    else
      target_options+=(--cross-prefix=x86_64-w64-mingw32-)
    fi
    extension=.exe
    ;;
  *)
    echo "Unsupported speech converter target: $target" >&2
    exit 1
    ;;
esac

mkdir -p "$output" "$work" "$work/lame" "$work/ffmpeg"
tar -xf "$sources/$lame_archive" -C "$work"
tar -xf "$sources/$ffmpeg_archive" -C "$work"
prefix="$work/lame-install"

(
  cd "$work/lame"
  CPPFLAGS= CFLAGS="-O2 -Wno-implicit-function-declaration" LDFLAGS= \
    "$work/$lame_tree/configure" --prefix="$prefix" "${lame_options[@]}"
  make -j "$jobs"
  make install
)

(
  cd "$work/ffmpeg"
  "$work/$ffmpeg_tree/configure" "${target_options[@]}" \
    --disable-network --disable-doc --disable-debug \
    --disable-gpl --disable-nonfree --disable-version3 --disable-x86asm \
    --disable-ffplay --disable-ffprobe --disable-avdevice --disable-swscale \
    --disable-everything --enable-static --disable-shared --enable-libmp3lame \
    --enable-demuxer=matroska,mov,ogg,wav,mp3 \
    --enable-decoder='aac*,alac,flac,mp3*,opus,vorbis,pcm_*' \
    --enable-muxer=mp3 --enable-encoder=libmp3lame --enable-protocol=file,pipe \
    --enable-filter=aformat,anull,aresample,asetpts,atrim \
    --extra-cflags="-I$prefix/include" --extra-ldflags="-L$prefix/lib"
  make -j "$jobs" "ffmpeg$extension"
)

cp "$work/ffmpeg/ffmpeg$extension" "$output/ffmpeg$extension"
cp "$work/$ffmpeg_tree/COPYING.LGPLv2.1" "$output/FFmpeg-COPYING.LGPLv2.1.txt"
cp "$work/$ffmpeg_tree/LICENSE.md" "$output/FFmpeg-LICENSE.md"
cp "$work/$lame_tree/COPYING" "$output/LAME-COPYING.txt"
cp "$work/$lame_tree/LICENSE" "$output/LAME-LICENSE.txt"

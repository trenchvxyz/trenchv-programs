#!/usr/bin/env bash
# Build the programs and compare each result with release/SHA256SUMS.
#
#   LLVM_BIN=/path/to/llvm/bin SBF_SDK=/path/to/platform-tools-sdk/sbf/c ./build.sh [program ...]
#
# LLVM_BIN  Anza LLVM for SBF (clang and ld.lld). See README for the version each release needs.
# SBF_SDK   Solana C SDK directory from Agave 2.3.13, holding inc/ and sbf.ld.
#
# The header search order is part of the build. See "Headers" in the README.
set -euo pipefail
: "${LLVM_BIN:?set LLVM_BIN}" "${SBF_SDK:?set SBF_SDK}"
cd "$(dirname "$0")"
programs=("$@")
[ ${#programs[@]} -gt 0 ] || programs=(open_market_lp open_market_claims open_market_unmatched open_market_leverage open_market_double trader_vault basket)
mkdir -p build
status=0
for p in "${programs[@]}"; do
  src="src/$p.c"
  flags=(-isystem sdk-headers -isystem "$SBF_SDK/inc")                       # bundled headers first
  case "$p" in
    basket)     src=src/basket.c; flags=(-DTRENCHV_SHARE_METADATA_V1 -isystem "$SBF_SDK/inc" -isystem sdk-headers) ;;
    basket_v1)  src=src/basket.c; flags=(-isystem "$SBF_SDK/inc" -isystem sdk-headers) ;;
    open_market)                  flags=(-isystem "$SBF_SDK/inc" -isystem sdk-headers) ;;
  esac
  "$LLVM_BIN/clang" -target sbf -mcpu=generic -O2 -Wall -Wextra -Werror -fno-builtin -fPIC -std=c17 \
    "${flags[@]}" -c "$src" -o "build/$p.o"
  "$LLVM_BIN/ld.lld" -z notext -shared --Bdynamic "$SBF_SDK/sbf.ld" --entry entrypoint \
    -z max-page-size=4096 "build/$p.o" -o "build/$p.so"
  built=$(sha256sum "build/$p.so" | cut -c1-64)
  want=$(awk -v f="$p.so" '$2==f{print $1}' release/SHA256SUMS)
  if [ "$built" = "$want" ]; then echo "match     $built  $p.so"; else echo "DIFFERENT $built  $p.so (release: $want)"; status=1; fi
done
exit $status

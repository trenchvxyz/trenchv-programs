"""Rebuild the three deployed Solana programs and compare their ELF bytes with the release IDLs."""

import argparse
import hashlib
import json
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parent
PROGRAMS = {"open_market_double": "trenchv_markets", "trader_vault": "trenchv_trader_vault", "basket": "trenchv_basket"}
DEFINES = {"basket": ["-DTRENCHV_SHARE_METADATA_V1"]}
SDK_HEADERS_FIRST = {"basket"}  # every other program reads sdk-headers/ first; see README


def verify(binary, metadata, *, padded=False):
    data = binary.read_bytes()
    size = metadata["binaryBytes"]
    if len(data) < size or (len(data) > size and (not padded or any(data[size:]))):
        raise SystemExit(f"{binary.name}: unexpected ELF length or trailing bytes")
    digest = hashlib.sha256(data[:size]).hexdigest()
    if digest != metadata["binarySha256"]:
        raise SystemExit(f"{binary.name}: SHA-256 mismatch ({digest})")
    print(f"{binary.name}  {size} bytes  {digest}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--llvm", type=Path, help="Anza LLVM bin directory")
    parser.add_argument("--sdk", type=Path, help="Solana C SDK directory with inc/ and sbf.ld")
    parser.add_argument("--out", type=Path, default=ROOT / "build")
    parser.add_argument("--verify-dumps", type=Path, help="verify solana program dumps in this directory")
    args = parser.parse_args()
    if not args.verify_dumps and not (args.llvm and args.sdk):
        parser.error("supply --llvm and --sdk to build, or --verify-dumps to check chain bytes")
    for program, idl_name in PROGRAMS.items():
        metadata = json.loads((ROOT / "idl" / f"{idl_name}.json").read_text())["metadata"]
        if args.verify_dumps:
            verify(args.verify_dumps / f"{program}.so", metadata, padded=True)
            continue
        args.out.mkdir(parents=True, exist_ok=True)
        obj, binary = args.out / f"{program}.o", args.out / f"{program}.so"
        includes = ["-isystem", ROOT / "sdk-headers", "-isystem", args.sdk / "inc"]
        if program in SDK_HEADERS_FIRST:
            includes = [includes[2], includes[3], includes[0], includes[1]]
        subprocess.run([
            args.llvm / "clang", "-target", "sbf", "-mcpu=generic", "-O2", "-Wall", "-Wextra",
            "-Werror", "-fno-builtin", "-fPIC", "-std=c17", *DEFINES.get(program, []), *includes,
            "-c", ROOT / "src" / f"{program}.c", "-o", obj,
        ], check=True)
        subprocess.run([
            args.llvm / "ld.lld", "-z", "notext", "-shared", "--Bdynamic", args.sdk / "sbf.ld",
            "--entry", "entrypoint", "-z", "max-page-size=4096", obj, "-o", binary,
        ], check=True)
        verify(binary, metadata)


if __name__ == "__main__":
    main()

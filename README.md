# TrenchV programs

The two Solana programs behind [trenchv.xyz](https://trenchv.xyz). Both are native C against the Solana C SDK. No Anchor, no Rust, no dependencies.

| | Markets | Trader vault |
|---|---|---|
| What it does | Long or short a Pump trader's index, settled in SOL | USDC vault and share token per trader, mirrored from the trader's buys |
| Program ID | `3Tx1rLXnhoimc7L4djeB8Gy3Zga42GzbDFK5qjxHCsfP` | `Awhz3XipqVHkFQ92CZ8VBrEByjXkowHz4CBDnb3AVwYw` |
| Source | `src/open_market_double.c` | `src/trader_vault.c` |
| Deployed binary | `release/open_market_double.so` | `release/trader_vault.so` |
| SHA-256 | `f0b0658b075e644ba22ff568a6bddcca02cd6659190b0b5b0f221ea8d60e074e` | `25c6e039fbceb993efbb49245e8d9c87a247491ed36002de7740856fb95c608b` |
| IDL | `idl/trenchv_markets.json` | `idl/trenchv_trader_vault.json` |

Account layouts, PDAs, opcodes and error codes are documented at [trenchv.xyz/developers.html](https://trenchv.xyz/developers.html).

## Layout

```
src/        program source
release/    every binary that has been deployed, with SHA256SUMS
idl/        Shank-layout IDLs, written by hand from the source
tests/      LiteSVM tests and mainnet IDL checks
build.sh    builds any release from src/ and compares against release/SHA256SUMS
build.py    the same for the two deployed programs, without a shell
TrenchV-Pump-Five-mainnet-walkthrough.mp4    screen recording of the Pump Five basket on mainnet
```

## How the programs are put together

Instruction data is a one-byte opcode followed by packed little-endian fields. Every account is fixed size and starts with an eight-byte ASCII tag.

The markets program was upgraded in place five times. Each release is its own entry file that turns on features in the shared source, so every earlier binary can still be rebuilt:

| Entry file | Adds |
|---|---|
| `open_market.c` | First release. Matched long and short positions per trader, one reserve. |
| `open_market_lp.c` | Public SOL deposits into the reserve, with a receipt per deposit. |
| `open_market_claims.c` | A winner gets their stake back at settlement and the profit as a claim on the reserve. |
| `open_market_unmatched.c` | Trader-funded orders that need no SOL on the other side (opcode 21, 1x). |
| `open_market_leverage.c` | 3x orders (opcode 22). |
| `open_market_double.c` | 2x orders (opcode 23). This is the build on mainnet. |

`trader_vault.c` has three optional feature macros (`TRENCHV_GUARDED_MIRROR`, `TRENCHV_SHARE_METADATA_V1`, `TRENCHV_BASKET_DIRECT_EXIT`). The deployed build defines none of them. The first is in `trader_mirror_policy.h`; the headers for the other two are not in this repository.

## Reproduce the deployed binaries

```
LLVM_BIN=/path/to/llvm/bin SBF_SDK=/path/to/platform-tools-sdk/sbf/c ./build.sh
```

The script compiles each program, links it, and prints `match` or `DIFFERENT` against `release/SHA256SUMS`. Without bash, `build.py` builds the two deployed programs and checks them against the hashes in the IDLs:

```
python build.py --llvm /path/to/llvm/bin --sdk /path/to/platform-tools-sdk/sbf/c
```

The output depends on the compiler version:

| Binary | Compiler |
|---|---|
| Everything except `open_market.so` | Anza LLVM for SBF, clang and lld 22.1.2 (`anza-xyz/llvm-project` at `a8f6f800`) |
| `open_market.so` | clang and lld 20.1.7 from platform-tools 1.54. Build it with `./build.sh open_market`. |

The C SDK headers and `sbf.ld` are from Agave 2.3.13. If clang cannot find `stdbool.h`, point `C_INC` at the toolchain's own C header directory.

To check the binary on chain, dump it and hash the first `ELF size` bytes. `solana program dump` returns the whole ProgramData buffer, which is zero-padded past the ELF.

```
solana program dump -u m 3Tx1rLXnhoimc7L4djeB8Gy3Zga42GzbDFK5qjxHCsfP markets.so
head -c 42576 markets.so | sha256sum

solana program dump -u m Awhz3XipqVHkFQ92CZ8VBrEByjXkowHz4CBDnb3AVwYw vault.so
head -c 25936 vault.so | sha256sum
```

`python build.py --verify-dumps DIR` does the same check on dumps saved as `DIR/open_market_double.so` and `DIR/trader_vault.so`.

## Tests

Python 3.12 and `solders` 0.29.0, which bundles LiteSVM.

```
pip install -r requirements.txt
python tests/smoke.py --build release
```

`smoke.py` is the short one to read first. It opens a 1 SOL long at 2x, moves the index from 100 to 110, and checks that settlement returns the stake and pays a 0.2 SOL claim. Then it deposits 1 USDC into a vault, checks the share balance, and redeems. Drop `--build release` to run it against your own `build/`.

The full suites:

```
cd tests
python litesvm_open_market.py
python litesvm_reserve_lp.py
python litesvm_claims.py
python litesvm_unmatched.py
python litesvm_leverage.py
python litesvm_double.py
python litesvm_receipt_payout.py
python litesvm_trader_vault.py
python litesvm_trader_vault.py --token22
```

The tests load the binaries in `release/` into a local Solana VM and send signed transactions with signature verification on. They do not use a network. A test fails by raising, and prints a summary when it passes.

Each markets test first re-runs the earlier suites against its own, newer binary, then tests the in-place upgrade from the previous release and the behaviour that release added. Between them they cover entries and exits on both sides, missed marks and outages, stake caps, batches of five positions that roll back together, deposits and withdrawals, and profit claims.

The vault test covers the first deposit, mirrored buys and sells on both sides of the $100,000 market cap floor, a wrong mirror signer, a reused sequence number, routed trades that deliver too little or omit the closing check, later deposits at a 1% premium, cash redemption, and in-kind redemption with a minimum that rolls back when unmet. `--token22` runs it with a Token-2022 mint.

Two more scripts check the IDLs against mainnet. They read accounts and simulate transactions over the public RPC. Nothing is signed or sent.

```
python verify_markets_idl.py ../idl/trenchv_markets.json
python verify_vault_idl.py ../idl/trenchv_trader_vault.json
```

## Limits

- Both programs are upgradeable by one key, `87Xx1eHxbtGj5U4j11VQMKRorKDY2A2M5QTvBJZ8YVSi`. There is no multisig or timelock.
- The trader index is computed off chain and written by one publisher key. The markets program checks freshness, ordering and bounds. It does not check that the number is right.
- The vault's mirror key chooses the trades. The vault program enforces delivery of the stated amounts, not the price. A holder can always redeem in kind with only their own signature.
- Profits on the markets program are claims against the reserve. Payment timing is not enforced on chain.
- Neither program has had an independent audit.

# TrenchV programs

The three Solana programs behind [trenchv.xyz](https://trenchv.xyz). All are native C against the Solana C SDK. No Anchor, no Rust, no dependencies.

| | Markets | Trader vault | Basket |
|---|---|---|---|
| What it does | Long or short a Pump trader's index, settled in SOL | USDC vault and share token per trader, mirrored from the trader's buys | One token backed by a fixed recipe of trader shares (Pump Five) |
| Program ID | `3Tx1rLXnhoimc7L4djeB8Gy3Zga42GzbDFK5qjxHCsfP` | `Awhz3XipqVHkFQ92CZ8VBrEByjXkowHz4CBDnb3AVwYw` | `ELKHExP7AYskyBSDEZbmNwUvv6L7ejPPn5FNmqgZM3SF` |
| Source | `src/open_market_double.c` | `src/trader_vault.c` | `src/basket.c` |
| Deployed binary | `release/open_market_double.so` | `release/trader_vault.so` | `release/basket.so` |
| ELF size | 42576 | 25936 | 21384 |
| SHA-256 | `f0b0658b…074e` | `25c6e039…608b` | `1d585062…9e62` |
| IDL | `idl/trenchv_markets.json` | `idl/trenchv_trader_vault.json` | `idl/trenchv_basket.json` |

Full hashes are in `release/SHA256SUMS` and in each IDL's `metadata`.

Account layouts, PDAs, opcodes and error codes are documented at [trenchv.xyz/developers.html](https://trenchv.xyz/developers.html).

## Layout

```
src/          program source
metadata-v1/  token-name header and name table compiled into the basket
sdk-headers/  the Solana C SDK headers the deployed builds were compiled against
release/      every binary that has been deployed, with SHA256SUMS
idl/          Shank-layout IDLs, written by hand from the source
tests/        LiteSVM tests and mainnet IDL checks
build.sh      builds any release from src/ and compares against release/SHA256SUMS
build.py      the same for the three deployed programs, without a shell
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

`trader_vault.c` has three optional feature macros (`TRENCHV_GUARDED_MIRROR`, `TRENCHV_SHARE_METADATA_V1`, `TRENCHV_BASKET_DIRECT_EXIT`). The deployed vault defines none of them. The header for the third is not in this repository.

`basket.c` holds a fixed recipe of two to ten trader share mints and issues one SPL token against it. Minting and redeeming are pro rata and in kind; there is no oracle, no rebalancing and no instruction that moves custody other than redeem. The deployed basket is built with `TRENCHV_SHARE_METADATA_V1`, which adds one instruction that creates the Metaplex name for the basket mint from the table in `metadata-v1/generated_share_names.inc`. `release/basket_v1.so` is the first release, without it.

## Reproduce the deployed binaries

```
LLVM_BIN=/path/to/llvm/bin SBF_SDK=/path/to/platform-tools-sdk/sbf/c ./build.sh
```

The script compiles each program, links it, and prints `match` or `DIFFERENT` against `release/SHA256SUMS`. Without bash, `build.py` builds the three deployed programs and checks them against the hashes in the IDLs:

```
python build.py --llvm /path/to/llvm/bin --sdk /path/to/platform-tools-sdk/sbf/c
```

The output depends on the compiler version:

| Binary | Compiler |
|---|---|
| Everything except the two below | Anza LLVM for SBF, clang and lld 22.1.2 (`anza-xyz/llvm-project` at `a8f6f800`) |
| `open_market.so`, `basket_v1.so` | clang and lld 20.1.7 from platform-tools 1.54. Build them with `./build.sh open_market basket_v1`. |

### Headers

`SBF_SDK` is the C SDK from Agave 2.3.13. It supplies `solana_sdk.h` and `sbf.ld`. The header search order also matters, because the releases were not all compiled against the same copy of `sol/*.h`:

| Binary | First on the include path |
|---|---|
| `open_market_lp`, `_claims`, `_unmatched`, `_leverage`, `_double`, `trader_vault` | `sdk-headers/`, an earlier Solana C SDK header set, then the Agave 2.3.13 headers |
| `open_market`, `basket`, `basket_v1` | the Agave 2.3.13 headers, then `sdk-headers/` for `stdbool.h` only |

The one difference that reaches the binary is in `sol/deserialize.h`: the Agave 2.3.13 version clamps `params->ka_num` to the size of the caller's account array, and the earlier one leaves it at the number of accounts in the transaction. Both scripts apply the right order per program, so there is nothing to configure. `sdk-headers/sol/` is from the Solana SDK and `sdk-headers/stdbool.h` is from LLVM; both are Apache-2.0 licensed and unmodified.

To check the binary on chain, dump it and hash the first `ELF size` bytes. `solana program dump` returns the whole ProgramData buffer, which is zero-padded past the ELF.

```
solana program dump -u m 3Tx1rLXnhoimc7L4djeB8Gy3Zga42GzbDFK5qjxHCsfP markets.so
head -c 42576 markets.so | sha256sum

solana program dump -u m Awhz3XipqVHkFQ92CZ8VBrEByjXkowHz4CBDnb3AVwYw vault.so
head -c 25936 vault.so | sha256sum

solana program dump -u m ELKHExP7AYskyBSDEZbmNwUvv6L7ejPPn5FNmqgZM3SF basket.so
head -c 21384 basket.so | sha256sum
```

`python build.py --verify-dumps DIR` does the same check on dumps saved as `DIR/open_market_double.so`, `DIR/trader_vault.so` and `DIR/basket.so`.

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
python litesvm_basket.py
```

The tests load the binaries in `release/` into a local Solana VM and send signed transactions with signature verification on. They do not use a network. A test fails by raising, and prints a summary when it passes.

Each markets test first re-runs the earlier suites against its own, newer binary, then tests the in-place upgrade from the previous release and the behaviour that release added. Between them they cover entries and exits on both sides, missed marks and outages, stake caps, batches of five positions that roll back together, deposits and withdrawals, and profit claims.

The vault test covers the first deposit, mirrored buys and sells on both sides of the $100,000 market cap floor, a wrong mirror signer, a reused sequence number, routed trades that deliver too little or omit the closing check, later deposits at a 1% premium, cash redemption, and in-kind redemption with a minimum that rolls back when unmet. `--token22` runs it with a Token-2022 mint.

The basket test runs the deployed basket and vault binaries together: a five-leg Pump Five recipe is created, minted and redeemed back to USDC, then repeated with the vaults' backing raised, lowered and topped up from outside, and with a second buyer entering after a gain.

Three more scripts check the IDLs against mainnet. They read accounts and simulate transactions over the public RPC. Nothing is signed or sent.

```
python verify_markets_idl.py ../idl/trenchv_markets.json
python verify_vault_idl.py ../idl/trenchv_trader_vault.json
python verify_basket_idl.py ../idl/trenchv_basket.json
```

## Limits

- All three programs are upgradeable by one key, `87Xx1eHxbtGj5U4j11VQMKRorKDY2A2M5QTvBJZ8YVSi`. There is no multisig or timelock.
- The trader index is computed off chain and written by one publisher key. The markets program checks freshness, ordering and bounds. It does not check that the number is right.
- The vault's mirror key chooses the trades. The vault program enforces delivery of the stated amounts, not the price. A holder can always redeem in kind with only their own signature.
- Profits on the markets program are claims against the reserve. Payment timing is not enforced on chain.
- A basket holds trader shares, so it inherits the vault limits above. Redeeming a basket returns shares, and turning those into USDC is a second redemption on each vault.
- None of the programs has had an independent audit.

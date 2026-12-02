# TrenchV programs

TrenchV tracks Pump.fun traders on Solana. Its markets program settles SOL long and short positions against a trader’s published index. Its trader vault issues shares in a separate spot portfolio for each trader. This repository contains the native C entry points, their compiled-in headers and the two public interface descriptions. [Developer reference](https://trenchv.xyz/developers)

| Mainnet program | Last deployment slot | ELF bytes |
| --- | ---: | ---: |
| [Markets · 3Tx1rLXnhoimc7L4djeB8Gy3Zga42GzbDFK5qjxHCsfP](https://explorer.solana.com/address/3Tx1rLXnhoimc7L4djeB8Gy3Zga42GzbDFK5qjxHCsfP) | 474918021 | 42,576 |
| [Trader vault · Awhz3XipqVHkFQ92CZ8VBrEByjXkowHz4CBDnb3AVwYw](https://explorer.solana.com/address/Awhz3XipqVHkFQ92CZ8VBrEByjXkowHz4CBDnb3AVwYw) | 474498030 | 25,936 |

Both source builds matched finalized mainnet program bytes at slot **476712755** on December 2, 2026. The IDLs record their full SHA-256 hashes. Both programs are upgradeable.

## Build and test

Use Python 3.10 or newer, Anza’s SBF clang and ld.lld 22.1.2 at commit `a8f6f80015a15cc519ad152779000fb8406be9c4`, and the C SDK from Agave 2.3.13. Point `--llvm` at the compiler binaries and `--sdk` at the directory containing `inc/` and `sbf.ld`. If your compiler distributes standard C headers separately, also pass `--headers /path/to/inc`. [Anza LLVM revision](https://github.com/anza-xyz/llvm-project/commit/a8f6f80015a15cc519ad152779000fb8406be9c4) · [Agave 2.3.13 release](https://github.com/anza-xyz/agave/releases/tag/v2.3.13)

```sh
python build.py --llvm /path/to/llvm/bin --sdk /path/to/platform-tools-sdk/sbf/c
python -m pip install -r requirements.txt
python tests/smoke.py
```

The build checks the size and SHA-256 of each output. The smoke tests sign local LiteSVM transactions with temporary keys. One test opens a 1 SOL position at 2× leverage, moves the index from 100 to 110, checks that settlement records a 0.2 SOL claim and pays it. The other deposits 1 USDC, checks the SPL share balance, and redeems the share after verifying the minimum-return check.

## Compare with mainnet

```sh
mkdir -p /tmp/trenchv-dumps
solana program dump -u mainnet-beta 3Tx1rLXnhoimc7L4djeB8Gy3Zga42GzbDFK5qjxHCsfP /tmp/trenchv-dumps/open_market_double.so
solana program dump -u mainnet-beta Awhz3XipqVHkFQ92CZ8VBrEByjXkowHz4CBDnb3AVwYw /tmp/trenchv-dumps/trader_vault.so
python build.py --verify-dumps /tmp/trenchv-dumps
```

The verifier checks each ELF against its pinned digest and accepts zero padding after the recorded ELF length.

## Settlement and trust

One key controls program upgrades, and one off-chain publisher supplies index marks. Neither program has had an independent audit. In the deployed trader-funded reserve mode, a winning position returns its principal and records a separate claim for profit. Paying that claim requires available funds. The vault’s mirror signer attests to the source fill and its pre-fill market cap. The smoke tests exercise local settlement and redemption with controlled inputs. Live copy execution, publisher availability and reserve funding require separate verification.

"""Exercise the markets and share vault ELFs in an isolated, signature-checking Solana VM."""

import argparse
import json
import struct
from pathlib import Path

from solders.account import Account
from solders.clock import Clock
from solders.instruction import AccountMeta, Instruction
from solders.keypair import Keypair
from solders.litesvm import LiteSVM
from solders.pubkey import Pubkey
from solders.system_program import ID as SYSTEM
from solders.token import ID as TOKEN
from solders.transaction import Transaction
from solders.transaction_metadata import FailedTransactionMetadata

ROOT = Path(__file__).resolve().parents[1]
TOKEN22 = Pubkey.from_string("TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb")
SOL = 1_000_000_000


def u64(*values):
    return struct.pack("<" + "Q" * len(values), *values)


class LocalProgram:
    def __init__(self, binary, idl_name):
        self.vm = LiteSVM().with_sigverify(True).with_blockhash_check(True)
        self.idl = json.loads((ROOT / "idl" / idl_name).read_text())
        self.address = Pubkey.from_string(self.idl["metadata"]["address"])
        self.vm.add_program(self.address, binary.read_bytes())
        self.payer = self.wallet()

    def wallet(self):
        wallet = Keypair()
        assert not isinstance(self.vm.airdrop(wallet.pubkey(), 10 * SOL), FailedTransactionMetadata)
        return wallet

    def pda(self, *seeds):
        return Pubkey.find_program_address([bytes(seed) for seed in seeds], self.address)[0]

    def slot(self, slot):
        self.vm.warp_to_slot(slot)
        self.vm.set_clock(Clock(slot, 0, 0, 0, 1_800_000_000 + slot))

    def send(self, name, keys, data=b"", *, signers=(), extra=(), reject=False):
        definition = next(ix for ix in self.idl["instructions"] if ix["name"] == name)
        metas = [AccountMeta(key, field["isSigner"], field["isMut"])
                 for key, field in zip(keys, definition["accounts"], strict=True)]
        payload = bytes([definition["discriminant"]["value"]]) + data
        instruction = Instruction(self.address, payload, [*metas, *extra])
        self.vm.expire_blockhash()
        tx = Transaction.new_signed_with_payer([instruction], self.payer.pubkey(),
                                              [self.payer, *signers], self.vm.latest_blockhash())
        result = self.vm.send_transaction(tx)
        assert isinstance(result, FailedTransactionMetadata) == reject, str(result)


def markets(binary):
    app = LocalProgram(binary, "trenchv_markets.json")
    admin, oracle, holder = (app.wallet() for _ in range(3))
    owner, user = admin.pubkey(), holder.pubkey()
    target = Pubkey.new_unique()
    reserve = app.pda(b"reserve", owner)
    market = app.pda(b"market", owner, target)
    lot = app.pda(b"lp-lot", reserve, owner, u64(0))
    position = app.pda(b"position", market, user, u64(0))

    def observation(epoch):
        return app.pda(b"observation", market, u64(epoch))

    def publish(slot, price):
        app.slot(slot + 40)
        app.send("publishMark", [oracle.pubkey(), market, observation(slot // 128), reserve],
                 u64(slot, price * 1_000_000), signers=[oracle])

    def resolve(epoch):
        app.send("resolve", [market, position, observation(epoch), user, user, reserve])

    app.slot(180)
    app.send("initializeReserve", [owner, reserve, SYSTEM], bytes(oracle.pubkey()) + u64(SOL), signers=[admin])
    app.send("initializeMarket", [owner, market, reserve, SYSTEM], bytes(target), signers=[admin])
    for step in ("activateLp", "activateTraderFunded"):
        app.send(step, [owner, reserve, lot, SYSTEM], signers=[admin])
    publish(140, 100)
    initial_balance = app.vm.get_balance(user)
    # 5 encodes a trader-funded 2x long in the openDouble instruction.
    app.send("openDouble", [user, market, position, observation(2), SYSTEM, reserve],
             bytes([5]) + u64(0, SOL, 2, 1, 10_000_000_000), signers=[holder])
    publish(290, 100)
    resolve(2)
    app.send("requestClose", [user, market, position, observation(3), SYSTEM, reserve], u64(3), signers=[holder])
    publish(410, 110)
    resolve(3)
    claim = app.vm.get_account(position)
    assert claim.data[:8] == b"PVODEBT1"
    assert struct.unpack_from("<Q", claim.data, 96)[0] == SOL // 5
    assert app.vm.get_balance(user) + claim.lamports == initial_balance
    app.send("payProfit", [owner, reserve, market, position, user, SYSTEM], u64(0, SOL // 5, 0), signers=[admin])
    assert app.vm.get_balance(user) == initial_balance + SOL // 5
    print("PASS markets: a 2x long from 100 to 110 returns its stake and records a 0.2 SOL claim, then pays it.")


def vault(binary):
    app = LocalProgram(binary, "trenchv_trader_vault.json")
    manager, holder = app.wallet(), app.wallet()
    target = Pubkey.new_unique()
    state = app.pda(b"trader-vault", manager.pubkey(), target)
    share = app.pda(b"trader-share", state)
    config = app.pda(b"mirror-config", manager.pubkey())
    usdc = Pubkey.from_string(next(c["value"] for c in app.idl["constants"] if c["name"] == "USDC_MINT"))

    def fixture(key, data):
        rent = app.vm.minimum_balance_for_rent_exemption(len(data))
        app.vm.set_account(key, Account(rent, bytes(data), TOKEN, False, 0))

    def token_account(mint, authority, amount):
        address = Pubkey.new_unique()
        data = bytearray(165)
        data[:72] = bytes(mint) + bytes(authority) + u64(amount)
        data[108] = 1
        fixture(address, data)
        return address

    def balance(account, offset=64):
        return struct.unpack_from("<Q", app.vm.get_account(account).data, offset)[0]

    amount = 1_000_000
    mint = bytearray(82)
    mint[:46] = struct.pack("<I", 1) + bytes(manager.pubkey()) + u64(amount) + bytes([6, 1])
    fixture(usdc, mint)
    custody = token_account(usdc, state, 0)
    cash = token_account(usdc, holder.pubkey(), amount)
    shares = token_account(share, holder.pubkey(), 0)
    app.send("configure", [manager.pubkey(), config, SYSTEM], bytes(manager.pubkey()), signers=[manager])
    app.send("initializeVault", [holder.pubkey(), manager.pubkey(), state, share, usdc, custody, SYSTEM, TOKEN, config],
             bytes(target), signers=[holder])
    accounts = [holder.pubkey(), state, share, shares, TOKEN]
    extra = [AccountMeta(custody, False, True), AccountMeta(cash, False, True), AccountMeta(TOKEN22, False, False)]
    app.send("deposit", accounts, u64(amount, amount), signers=[holder], extra=extra)
    assert (balance(cash), balance(custody), balance(shares), balance(share, 36)) == (0, amount, amount, amount)
    app.send("redeem", accounts, u64(amount, amount + 1), signers=[holder], extra=extra, reject=True)
    assert (balance(custody), balance(shares)) == (amount, amount)
    app.send("redeem", accounts, u64(amount, amount), signers=[holder], extra=extra)
    assert (balance(cash), balance(custody), balance(shares), balance(share, 36)) == (amount, 0, 0, 0)
    print("PASS vault: 1 USDC mints one share, an unmet minimum preserves balances, and full redemption returns 1 USDC.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", type=Path, default=ROOT / "build")
    args = parser.parse_args()
    markets(args.build / "open_market_double.so")
    vault(args.build / "trader_vault.so")

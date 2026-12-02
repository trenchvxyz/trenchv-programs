"""Signed 3× orders against the release ELF, including every funding mode."""
from pathlib import Path

import litesvm_unmatched as previous
from litesvm_claims import Pool, PRICE, SOL, SYSTEM, instruction, meta, u64
from litesvm_open_market import PROGRAM, Pubkey, pda

BINARY = Path(__file__).resolve().parents[1] / "release" / "open_market_leverage.so"
OPEN = 22
MAX_PRICE = 10_000_000_000


def publish(pool, slot, price):
    pool.clock(slot + 40)
    pool.send(instruction(1, [pool.signer(pool.oracle), pool.w(pool.market),
              pool.w(pool.obs(slot // 128)), meta(pool.reserve)], u64(slot, price)), pool.oracle)


def order(pool, opcode, side, low=1, high=MAX_PRICE, amount=SOL):
    return instruction(opcode, [pool.signer(pool.trader), pool.w(pool.market), pool.w(pool.pos(0)),
                       pool.w(pool.obs(2)), meta(SYSTEM), pool.w(pool.reserve)],
                       bytes([side]) + u64(0, amount, 2, low, high))


def scenario(mode, side, entry, exit_price, *, path="target", legacy=False, held_binary=False,
             release=BINARY, multiple=3, amount=SOL, prior_binary=None):
    binary = release.read_bytes()
    initial_binary = (BINARY.parent / "open_market_lp.so").read_bytes() if held_binary else (
        prior_binary.read_bytes() if prior_binary else binary)
    pool = Pool(initial_binary, SOL if mode != "trader" else 0)
    if mode == "deferred":
        pool.activate()
    if mode == "trader":
        previous.activate(pool)
    base = {"immediate": 0, "deferred": 2, "trader": 4}[mode]
    publish(pool, 140, entry)
    original_cash = pool.cash()
    before = pool.svm.get_balance(pool.trader.pubkey())
    levered_op = 23 if multiple == 2 else OPEN
    if not held_binary:
        # Every alternate mode's signed terms must be refused atomically.
        for other in {0, 2, 4} - {base}:
            pool.send(order(pool, levered_op, other + side), pool.trader, reject=4)
        assert pool.cash() == original_cash and pool.closed(pool.pos(0))
    opcode = {"immediate": 2, "deferred": 20, "trader": 21}[mode] if legacy else levered_op
    wire_side = side if legacy else base + side
    pool.send(order(pool, opcode, wire_side, low=entry + 1 if path == "refund" else 1, amount=amount), pool.trader)
    if held_binary or prior_binary:
        pool.svm.add_program(PROGRAM, binary)
    state = pool.svm.get_account(pool.pos(0)).data
    assert state[104] == side and state[106] == (0 if legacy else multiple)
    assert pool.val(pool.reserve, 136) == (0 if mode == "trader" else amount)
    publish(pool, 290, entry)
    pool.resolve(0, 2)
    if path == "refund":
        assert pool.closed(pool.pos(0)) and pool.cash() == original_cash
        assert before == pool.svm.get_balance(pool.trader.pubkey())
        return
    if path == "target":
        pool.close(0, 3)
        publish(pool, 410, exit_price)
        pool.resolve(0, 3)
    else:
        publish(pool, 410, exit_price)
        if path == "fallback":
            pool.close(0, 4)
            pool.clock(704)
            pool.resolve(0, 4)
        elif path == "outage":
            pool.clock(4600)
            pool.send(instruction(5, [pool.w(pool.market), pool.w(pool.pos(0)),
                      pool.w(pool.trader.pubkey()), pool.w(pool.reserve)]))
        else:
            raise AssertionError(path)
    size = min(amount, amount * abs(exit_price - entry) * (1 if legacy else multiple) // entry)
    gain = size if (exit_price >= entry) == (side == 1) else -size
    if mode != "immediate" and gain > 0:
        # Principal returned; the outstanding gain and the rent-backed IOU
        # survive until an owner payment. Check the final realized balance.
        assert pool.svm.get_account(pool.pos(0)).data[:8] == b"PVODEBT1"
        assert pool.val(pool.pos(0), 96) == pool.val(pool.reserve, 168) == gain
        assert pool.cash() == original_cash
        pool.send(pool.payment(0, pool.owner, gain, 0), pool.owner)
    else:
        assert pool.cash() == original_cash - gain
    assert pool.closed(pool.pos(0))
    assert pool.val(pool.reserve, 136) == pool.val(pool.reserve, 120) == 0
    assert pool.svm.get_balance(pool.trader.pubkey()) == before + gain


def full_trader_funded_order(side, *, second_market=False, release=BINARY, multiple=3):
    pool = Pool(release.read_bytes(), 0)
    previous.activate(pool)
    if second_market:
        pool.target = Pubkey.new_unique()
        pool.market = pda(b'market', pool.owner.pubkey(), pool.target)
        pool.send(instruction(0, [pool.signer(pool.provider),pool.w(pool.market),meta(pool.reserve),meta(SYSTEM)],
                              bytes(pool.target)), pool.provider)
    pool.publish(140, 100)
    before = pool.svm.get_balance(pool.trader.pubkey())
    pool.send([pool.open(23 if multiple == 2 else OPEN, i, 2, side=4+side) for i in range(5)], pool.trader)
    assert pool.cash() == pool.val(pool.reserve, 136) == 0
    assert sum(pool.val(pool.pos(i), 80) for i in range(5)) == 5 * SOL
    pool.publish(290, 100)
    for i in range(5):
        pool.resolve(i, 2)
        pool.close(i, 3)
    pool.publish(410, 110 if side == 1 else 90)
    for i in range(5):
        pool.resolve(i, 3)
    # All principal is back; the wallet has only the five receipt rents outstanding.
    claim_rent = sum(pool.svm.get_balance(pool.pos(i)) for i in range(5))
    assert pool.svm.get_balance(pool.trader.pubkey()) + claim_rent == before
    gain = multiple * SOL // 2
    assert pool.val(pool.reserve, 168) == gain and pool.cash() == 0
    owner_before = pool.svm.get_balance(pool.owner.pubkey())
    payments = [pool.payment(i, pool.owner, gain//5, 0) for i in range(5)]
    pool.send(payments, pool.owner)
    assert pool.val(pool.reserve, 168) == pool.cash() == 0
    assert pool.svm.get_balance(pool.owner.pubkey()) == owner_before - gain
    assert pool.svm.get_balance(pool.trader.pubkey()) == before + gain
    assert all(pool.closed(pool.pos(i)) for i in range(5))


def run():
    previous.BINARY = BINARY
    previous.run()
    for mode in ("immediate", "deferred", "trader"):
        for side in (1, 2):
            for mark in (90 * PRICE, 110 * PRICE, 100 * PRICE, 400 * PRICE):
                scenario(mode, side, 100 * PRICE, mark)
            scenario(mode, side, 100 * PRICE, 110 * PRICE, path="refund")
            scenario(mode, side, 100 * PRICE, 110 * PRICE, path="fallback")
            scenario(mode, side, 100 * PRICE, 90 * PRICE, path="outage")
            scenario(mode, side, 100 * PRICE, 110 * PRICE, legacy=True)
    # Maximal raw values, the one-lamport boundary bracketing the cap and
    # double-rounding regressions at small changes; signed against the real ELF.
    for mark in (1, 6_666_666_666, 6_666_666_667, MAX_PRICE - 4):
        scenario("immediate", 2, MAX_PRICE, mark)
    scenario("immediate", 1, 1, MAX_PRICE)
    scenario("immediate", 1, 7, 9)
    scenario("immediate", 1, 100 * PRICE, 120 * PRICE, legacy=True, held_binary=True)
    # Production currently uses a matched reserve. Leverage changes the payoff
    # slope only: the collateral must still be fully matched, including when
    # several positions compose one order.
    small = Pool(BINARY.read_bytes(), 5_000_000)
    small.publish(140, 100)
    small.send(small.open(OPEN, 0, 2, amount=5_000_001), small.trader, reject=9)
    assert small.cash() == 5_000_000 and small.closed(small.pos(0))
    small.send(small.open(OPEN, 0, 2, side=2, amount=5_000_000), small.trader)
    assert small.cash() == 0 and small.val(small.reserve, 136) == 5_000_000
    batch = Pool(BINARY.read_bytes(), 5 * SOL)
    batch.publish(140, 100)
    before = batch.svm.get_balance(batch.trader.pubkey())
    batch.send([batch.open(OPEN, i, 2, side=2) for i in range(5)], batch.trader)
    batch.publish(290, 100)
    for i in range(5):
        batch.resolve(i, 2)
        batch.close(i, 3)
    batch.publish(410, 90)
    for i in range(5):
        batch.resolve(i, 3)
    assert batch.svm.get_balance(batch.trader.pubkey()) == before + 3 * SOL // 2
    assert batch.cash() == 7 * SOL // 2 and batch.val(batch.reserve, 136) == 0
    full_trader_funded_order(1)
    full_trader_funded_order(2, second_market=True)
    print("5 SOL trader-funded 3× long and short, on separate markets: zero matching SOL, 5 SOL principal returned, 1.5 SOL paid from owner wallet.")
    print("Signed 3× long and short settlements passed in all three modes, plus a real v2 ticket settled at 1× after upgrade.")


if __name__ == "__main__":
    run()

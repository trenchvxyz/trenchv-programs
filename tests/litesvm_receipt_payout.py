"""Settle a claim using the owner's fixed principal receipt and fee surplus atomically."""
from litesvm_unmatched import Pool, SOL, activate, instruction, u64
from litesvm_double import DOUBLE


def run():
    pool = Pool(DOUBLE.read_bytes(), 0)
    activate(pool)
    pool.mint(15, pool.owner, 1, 7 * SOL)
    pool.donate(SOL // 4)
    pool.publish(140, 100)
    pool.send(pool.open(21, 0, 2), pool.trader)
    pool.publish(290, 100)
    pool.resolve(0, 2)
    pool.close(0, 3)
    pool.publish(410, 200)
    pool.resolve(0, 3)
    assert pool.val(pool.pos(0), 96) == SOL
    lot = pool.lot(pool.owner, 1)
    shortfall = 3 * SOL // 4
    withdraw = instruction(16, [pool.signer(pool.owner), pool.w(pool.reserve), pool.w(lot)],
                           u64(1, shortfall, shortfall))
    owner_before = pool.svm.get_balance(pool.owner.pubkey())
    trader_before = pool.svm.get_balance(pool.trader.pubkey())
    rent = pool.svm.get_balance(pool.pos(0))
    pool.send([withdraw, pool.payment(0, pool.owner, SOL - 1, SOL // 4)], pool.owner, reject=7)
    assert pool.val(lot, 88) == 7 * SOL and pool.val(pool.reserve, 168) == SOL
    pool.send([withdraw, pool.payment(0, pool.owner, SOL, SOL // 4)], pool.owner)
    assert pool.val(lot, 88) == 7 * SOL - shortfall == pool.cash()
    assert pool.closed(pool.pos(0)) and pool.val(pool.reserve, 168) == 0
    assert pool.svm.get_balance(pool.owner.pubkey()) == owner_before
    assert pool.svm.get_balance(pool.trader.pubkey()) == trader_before + SOL + rent
    pool.withdraw(16, pool.owner, 1, 7 * SOL - shortfall)
    assert pool.cash() == 0
    print("1 SOL paid: 0.25 surplus plus 0.75 launch principal. Remaining 6.25 SOL withdrawn. Failed payment rolled back.")


if __name__ == "__main__":
    run()

"""Signed VM checks for principal escrow, legacy accounts and deferred profits."""
import hashlib
from pathlib import Path

import litesvm_claims as v3
from litesvm_claims import Pool, SOL, SYSTEM, PRICE, Pubkey, instruction, meta, pda, u64

BINARY = Path(__file__).resolve().parents[1] / "release" / 'open_market_unmatched.so'


def activate(pool, reject=None):
    pool.send(instruction(19, [pool.signer(pool.owner), pool.w(pool.reserve),
              pool.w(pool.lot(pool.owner, 0)), meta(SYSTEM)]), pool.owner, reject=reject)


def run():
    # Exercise v1, v2 and matched v3 through the very same executable.
    v3.BINARY = BINARY
    v3.run()
    binary = BINARY.read_bytes()
    s = Pool(binary, 0)
    assert s.cash() == 0
    s.publish(140, 100)
    s.send(s.open(21, 0, 2), s.trader, reject=4)
    activate(s)
    assert s.svm.get_account(s.reserve).data[:8] == b'PVOVLT04'
    assert s.cash() == s.val(s.reserve, 136) == 0
    activate(s, reject=4)
    s.activate(reject=4)
    s.send(s.open(2, 0, 2), s.trader, reject=4)
    s.send(s.open(20, 0, 2), s.trader, reject=4)

    longs, shorts = range(5), range(5, 10)
    entries = [s.open(21, n, 2) for n in longs]
    # A single invalid ticket cannot partially lock a customer's other stakes.
    balance = s.svm.get_balance(s.trader.pubkey())
    s.send(entries[:-1] + [s.open(21, 4, 2, amount=SOL+1)], s.trader, reject=7)
    assert s.svm.get_balance(s.trader.pubkey()) == balance and s.closed(s.pos(0))
    s.send(entries, s.trader)
    s.send([s.open(21, n, 2, side=2) for n in shorts], s.trader)
    rent = s.val(s.pos(0), 112)
    obs_rent = s.svm.get_balance(s.obs(2))
    assert balance-s.svm.get_balance(s.trader.pubkey()) == 10*SOL+10*rent+obs_rent
    assert all(s.svm.get_balance(s.pos(n)) == SOL+rent for n in range(10))
    assert s.cash() == s.val(s.reserve, 136) == 0 and s.val(s.reserve, 120) == 10

    # Depositors can take all principal back even while these orders are open.
    s.mint(15, s.provider, 1, 2*SOL)
    s.withdraw(16, s.provider, 1, 2*SOL)
    assert s.cash() == s.val(s.reserve, 160) == 0
    s.publish(290, 100)
    for n in range(10):
        s.resolve(n, 2)
        s.close(n, 3)
    s.publish(410, 120)
    before = s.svm.get_balance(s.trader.pubkey())
    for n in longs:
        s.resolve(n, 3)
    assert s.svm.get_balance(s.trader.pubkey()) - before == 5*SOL
    assert s.cash() == 0 and s.val(s.reserve, 168) == SOL
    assert all(s.val(s.pos(n), 96) == SOL//5 for n in longs)
    s.send(s.payment(0, s.owner, SOL//5, SOL//5), s.owner, reject=9)
    before = s.svm.get_balance(s.trader.pubkey())
    owner_before = s.svm.get_balance(s.owner.pubkey())
    s.send([s.payment(n, s.owner, SOL//5, 0) for n in longs], s.owner)
    assert s.svm.get_balance(s.trader.pubkey()) - before == SOL + 5*rent
    assert owner_before-s.svm.get_balance(s.owner.pubkey()) == SOL
    assert s.cash() == s.val(s.reserve, 168) == 0
    s.send(s.payment(0, s.owner, SOL//5, 0), s.owner, reject=2)
    before = s.svm.get_balance(s.trader.pubkey())
    for n in shorts:
        s.resolve(n, 3)
    assert s.svm.get_balance(s.trader.pubkey()) - before == 4*SOL + 5*rent + obs_rent
    assert s.cash() == SOL and s.val(s.reserve, 136) == s.val(s.reserve, 120) == 0
    print('Rent-only reserve: simultaneous 5 SOL long and 5 SOL short each escrowed the trader’s entire stake. '
          'No reserve SOL moved or locked. The 20% winner received exactly 5 SOL, followed by a 1 SOL owner payment. '
          'The losing side received 4 SOL plus rent and the reserve gained exactly 1 SOL.')

    # Exercise neutral/refund branches, a short win and a loss capped to stake.
    t = Pool(binary, 0)
    activate(t)
    t.publish(140, 100)
    t.send(t.open(21, 0, 2), t.trader)
    t.clock(500)
    t.resolve(0, 2)
    assert t.cash() == t.val(t.reserve, 168) == 0 and t.closed(t.pos(0))
    t.publish(520, 100)
    before = t.svm.get_balance(t.trader.pubkey())
    t.send(t.open(21, 1, 5), t.trader)
    # Personal limits on this entry are 1–1,000; a valid published 1,001 causes refund.
    t.publish(660, 1001)
    t.resolve(1, 5)
    assert t.svm.get_balance(t.trader.pubkey()) == before and t.closed(t.pos(1))
    t.send(t.open(21, 2, 6), t.trader)
    t.publish(790, 100)
    t.resolve(2, 6)
    t.close(2, 7)
    t.publish(920, 100)
    t.resolve(2, 7)
    assert t.cash() == t.val(t.reserve, 168) == 0 and t.svm.get_balance(t.trader.pubkey()) == before
    t.send([t.open(21, n, 8, side=2) for n in range(3, 8)], t.trader)
    t.publish(1050, 100)
    for n in range(3, 8):
        t.resolve(n, 8)
        t.close(n, 9)
    t.publish(1170, 80)
    for n in range(3, 8):
        t.resolve(n, 9)
    assert t.cash() == 0 and t.val(t.reserve, 168) == SOL
    assert all(t.val(t.pos(n), 96) == SOL//5 for n in range(3, 8))
    t.send(t.open(21, 8, 10, side=2), t.trader)
    t.publish(1310, 100)
    t.resolve(8, 10)
    t.close(8, 11)
    t.publish(1440, 250)
    t.resolve(8, 11)
    assert t.cash() == SOL and t.closed(t.pos(8))
    t.send([t.payment(n, t.provider, SOL//5, SOL//5) for n in range(3, 8)], t.provider)
    assert t.cash() == t.val(t.reserve, 168) == 0
    print('Both directions accepted 5 SOL with zero free liquidity. Missed and out-of-bounds entries and flat exits '
          'returned full stake. A total loss entered the reserve and funded five outstanding short-profit claims.')

    # A prior v3 holder and an unpaid v3 claim survive a v4 activation unchanged.
    old = Pool(binary, SOL)
    old.activate()
    old.publish(140, 100)
    old.send(old.open(20, 0, 2), old.trader)
    activate(old, reject=4)
    old.publish(290, 100)
    old.resolve(0, 2)
    old.close(0, 3)
    old.publish(410, 120)
    old.resolve(0, 3)
    owed = old.svm.get_account(old.pos(0))
    previous = old.svm.get_account(old.reserve)
    activate(old)
    current = old.svm.get_account(old.reserve)
    assert previous.data[8:] == current.data[8:] and previous.lamports == current.lamports
    assert old.svm.get_account(old.pos(0)) == owed
    old.withdraw(16, old.owner, 0, SOL)
    assert old.cash() == 0
    old.send(old.open(20, 1, 4), old.trader, reject=4)
    old.send(old.open(21, 1, 4), old.trader)
    old.send(old.payment(0, old.owner, SOL//5, 0), old.owner)
    assert old.cash() == old.val(old.reserve, 168) == 0
    print('Previous matched v3 must settle open trades before switching. Its unpaid claim survived, was paid once, '
          'and its existing depositor withdrew the principal while new trading proceeded from an empty vault.')

    # Any wallet can initialize another eligible index market; all positions on
    # it can resolve a missing exit mark or a prolonged outage without a match.
    more = Pool(binary, 0)
    activate(more)
    more.target = Pubkey.new_unique()
    more.market = pda(b'market', more.owner.pubkey(), more.target)
    more.send(instruction(0, [more.signer(more.provider), more.w(more.market), meta(more.reserve), meta(SYSTEM)],
                          bytes(more.target)), more.provider)
    assert more.cash() == 0
    more.publish(140, 100)
    more.send([more.open(21, n, 2) for n in (0, 1)], more.trader)
    more.publish(290, 100)
    more.resolve(0, 2)
    more.resolve(1, 2)
    more.publish(410, 150)
    more.close(0, 4)
    more.clock(704)
    before = more.svm.get_balance(more.trader.pubkey())
    more.resolve(0, 4)
    assert more.svm.get_balance(more.trader.pubkey()) - before == SOL + obs_rent
    assert more.val(more.pos(0), 96) == SOL//2 and more.val(more.pos(0), 128) == 150*PRICE
    more.clock(4600)
    before = more.svm.get_balance(more.trader.pubkey())
    more.send(instruction(5, [more.w(more.market), more.w(more.pos(1)),
                              more.w(more.trader.pubkey()), more.w(more.reserve)]))
    assert more.svm.get_balance(more.trader.pubkey()) - before == SOL
    assert more.val(more.pos(1), 96) == SOL//2 and more.val(more.reserve, 168) == SOL
    assert more.cash() == more.val(more.reserve, 136) == 0
    print('A different wallet initialized a new market after activation with zero free SOL. Its missed exit and '
          'outage exit each returned full stake from escrow and recorded the correct profit with zero reserve debit.')
    print(f'{s.count+t.count+old.count+more.count} additional signed trader-funded checks, peak {max(s.peak,t.peak,old.peak,more.peak)} CU. '
          f'{len(binary)} bytes, SHA256 {hashlib.sha256(binary).hexdigest()}')


if __name__ == '__main__':
    run()

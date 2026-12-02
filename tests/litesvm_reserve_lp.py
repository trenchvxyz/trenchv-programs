"""Exercise the production SBF binary in a signed local Solana VM, including the legacy suite."""
import hashlib
from pathlib import Path

import litesvm_open_market as legacy
from litesvm_open_market import (
    SYSTEM, PROGRAM, SOL, PRICE, AccountMeta, Clock, FailedTransactionMetadata, Keypair,
    LiteSVM, Pubkey, Transaction, TransferParams, field, instruction, meta, pda,
    set_compute_unit_limit, transfer, u64,
)

BINARY = Path(__file__).resolve().parents[1] / "release" / "open_market_lp.so"
MAX = 2**64-1
START = 1_800_000_000


def run():
    legacy.BINARY = BINARY
    legacy.run()
    binary = BINARY.read_bytes()
    svm = LiteSVM().with_sigverify(True).with_blockhash_check(True)
    svm.add_program(PROGRAM, binary)
    payer, admin, alice, bob, trader, feed = [Keypair() for _ in range(6)]
    for wallet in (payer, admin, alice, bob, trader, feed):
        assert not isinstance(svm.airdrop(wallet.pubkey(), 20*SOL), FailedTransactionMetadata)
    reserve = pda(b"reserve",admin.pubkey())
    target = Pubkey.new_unique()
    market = pda(b"market",admin.pubkey(),target)
    transactions = peak = 0

    def at(slot, seconds):
        svm.warp_to_slot(slot)
        svm.set_clock(Clock(slot, 0, 0, 0, START+seconds))

    def send(ix, *signers, reject=None):
        nonlocal transactions, peak
        transactions += 1
        tx = Transaction.new_signed_with_payer([set_compute_unit_limit(180_000+transactions),ix],
            payer.pubkey(),[payer,*signers],svm.latest_blockhash())
        outcome = svm.send_transaction(tx)
        if reject is None:
            assert not isinstance(outcome, FailedTransactionMetadata), (transactions, str(outcome))
            assert outcome.signature() == tx.signatures[0]
            peak = max(peak,outcome.compute_units_consumed())
        else:
            assert isinstance(outcome, FailedTransactionMetadata), (transactions,"unexpected success")
            assert f"custom program error: {hex(reject)}" in "\n".join(outcome.meta().logs()), (transactions, str(outcome))

    def writable(address):
        return meta(address,True)

    def signer(wallet):
        return meta(wallet.pubkey(),True,True)

    def lot(wallet,nonce):
        return pda(b"lp-lot",reserve,wallet.pubkey(),u64(nonce))

    def value(key,offset):
        return field(svm.get_account(key),offset)

    def cash():
        return svm.get_balance(reserve)-value(reserve,112)

    def removed(key):
        account = svm.get_account(key)
        return account is None or account.lamports == 0

    def donate(amount):
        send(transfer(TransferParams(from_pubkey=admin.pubkey(),to_pubkey=reserve,lamports=amount)),admin)

    def activate(wallet, reject=None):
        send(instruction(10,[signer(wallet),writable(reserve),writable(lot(wallet,0)),meta(SYSTEM)]),wallet,reject=reject)

    def mint(wallet,nonce,amount,minimum, reject=None):
        address=lot(wallet,nonce)
        send(instruction(11,[signer(wallet),writable(reserve),writable(address),meta(SYSTEM)],u64(nonce,amount,minimum)),wallet,reject=reject)
        return address

    def take(wallet,nonce,amount,maximum=MAX,reject=None, receipt=None):
        send(instruction(12,[signer(wallet),writable(reserve),writable(receipt or lot(wallet,nonce))],u64(nonce,amount,maximum)),wallet,reject=reject)

    def close_lot(wallet,nonce,reject=None):
        send(instruction(13,[signer(wallet),writable(reserve),writable(lot(wallet,nonce))],u64(nonce)),wallet,reject=reject)

    def obs(epoch):
        return pda(b"observation",market,u64(epoch))

    def publish(slot,price):
        send(instruction(1,[signer(feed),writable(market),writable(obs(slot//128)),meta(reserve)],u64(slot,price*PRICE)),feed)

    def enter(nonce,amount,epoch):
        pos=pda(b"position",market,trader.pubkey(),u64(nonce))
        send(instruction(2,[signer(trader),writable(market),writable(pos),writable(obs(epoch)),meta(SYSTEM),writable(reserve)],
            bytes([1])+u64(nonce,amount,epoch,PRICE,1000*PRICE)),trader)
        return pos

    def resolve(pos,epoch):
        send(instruction(4,[writable(market),writable(pos),writable(obs(epoch)),writable(trader.pubkey()),writable(trader.pubkey()),writable(reserve)]))

    def exit_order(pos,epoch):
        send(instruction(3,[signer(trader),writable(market),writable(pos),writable(obs(epoch)),meta(SYSTEM),writable(reserve)],u64(epoch)),trader)

    at(148,0)
    send(instruction(9,[signer(admin),writable(reserve),meta(SYSTEM)],bytes(feed.pubkey())+u64(SOL)),admin)
    send(instruction(0,[signer(admin),writable(market),meta(reserve),meta(SYSTEM)],bytes(target)),admin)
    donate(SOL)
    mint(alice,1,SOL,1,reject=4)
    publish(100,100)
    pending=enter(0,SOL,2)
    activate(admin,reject=4)
    at(520,5)
    resolve(pending,2)
    assert cash()==SOL
    activate(alice,reject=3)
    old_rent=value(reserve,112)
    activate(admin)
    assert len(svm.get_account(reserve).data)==160 and svm.get_account(reserve).data[:8]==b"PVOVLT02"
    assert value(reserve,112)>old_rent and cash()==SOL and value(reserve,128)==SOL
    founder=lot(admin,0)
    assert value(founder,80)==value(founder,88)==SOL and value(founder,96)==START+5
    assert value(reserve,136)==0 and value(reserve,144)==1 and value(reserve,152)==1
    activate(admin,reject=4)
    send(instruction(6,[signer(admin),writable(reserve)],u64(1)),admin,reject=4)
    take(admin,0,SOL,SOL)
    assert cash()==value(reserve,128)==0 and removed(founder)
    print("Legacy live positions block migration. Existing principal survived rent growth and was immediately redeemable. Admin reserve withdrawal is disabled after activation.")

    at(525,10)
    first=mint(alice,1,SOL,SOL)
    assert len(svm.get_account(first).data)==120 and svm.get_account(first).data[:8]==b"PVOLP001"
    assert svm.get_account(first).data[8:40]==bytes(reserve) and svm.get_account(first).data[40:72]==bytes(alice.pubkey())
    assert value(first,80)==value(first,88)==SOL and value(first,96)==START+10
    assert value(first,72)==1 and value(first,104)==1
    mint(alice,1,1,1,reject=7)
    donate(SOL//4)
    take(bob,1,1,receipt=first,reject=2)
    close_lot(alice,1,reject=4)
    take(alice,1,SOL,8*SOL//10-1,reject=5)
    assert value(first,80)==SOL and cash()==5*SOL//4
    take(alice,1,SOL+1,reject=6)
    take(alice,1,SOL,8*SOL//10)
    assert value(first,88)==0 and value(first,80)==SOL//5 and cash()==SOL//4
    at(530,1810)
    second=mint(bob,2,5*SOL//4,SOL)
    assert value(second,96)==START+1810 and value(first,96)==START+10
    at(531,3609)
    take(alice,1,1,reject=6)
    assert cash()==3*SOL//2 and value(first,88)==0
    at(532,3610)
    before=svm.get_balance(alice.pubkey())
    rent=svm.get_balance(first)
    take(alice,1,SOL//4,SOL//5)
    assert removed(first) and svm.get_balance(alice.pubkey())-before==SOL//4+rent
    donate(SOL//4)
    take(bob,2,5*SOL//4+1,reject=6)
    at(533,5410)
    take(bob,2,3*SOL//2,SOL)
    assert removed(second) and value(reserve,128)==cash()==0
    print("Alice withdrew all original principal immediately. Only her 0.25 SOL profit remained locked at 3,599s. She received it at 3,600s. Bob's independently timed entry preserved both clocks.")

    at(540,5420)
    pool=mint(alice,3,2*SOL,2*SOL)
    publish(500,100)
    live=enter(1,SOL,5)
    assert cash()==value(reserve,136)==SOL and value(reserve,120)==1
    # At most 2 SOL can return from the pending trade. Mint at its upper bound.
    mint(bob,4,3*SOL,2*SOL+1,reject=5)
    assert removed(lot(bob,4)) and cash()==SOL and value(reserve,144)==4
    take(alice,3,SOL,reject=5)  # A pending trade cannot lose its final owner.
    another=mint(bob,4,3*SOL,2*SOL)
    assert value(another,80)==2*SOL and value(reserve,128)==4*SOL and cash()==4*SOL
    take(alice,3,2*SOL+1,reject=6)
    take(bob,4,2*SOL+1,reject=5) # Cannot move a future loss onto a remaining LP.
    at(700,5460)
    publish(655,100)
    resolve(live,5)
    exit_order(live,6)
    at(850,5510)
    publish(800,200)
    resolve(live,6)
    assert value(reserve,136)==0 and value(reserve,120)==0 and cash()==4*SOL
    take(alice,3,2*SOL,2*SOL)
    take(bob,4,2*SOL,2*SOL)
    assert removed(pool) and removed(another) and value(reserve,128)==cash()==0
    print("Public SOL matched a real index order. A trader's 1 SOL gain reduced the pool by exactly 1 SOL. Deposit and exit bounds held while collateral was committed.")

    third=mint(alice,5,SOL,SOL)
    wiped=enter(2,SOL,7)
    at(960,5530)
    publish(925,100)
    resolve(wiped,7)
    exit_order(wiped,8)
    at(1100,5540)
    publish(1060,200)
    resolve(wiped,8)
    assert value(reserve,128)==value(third,80)==SOL and cash()==value(reserve,136)==0
    newest=mint(bob,6,SOL,SOL)
    assert value(reserve,152)==value(newest,104)==2 and value(third,104)==1
    take(alice,5,1,reject=7)
    close_lot(alice,5)
    assert value(reserve,128)==SOL and removed(third)
    take(bob,6,SOL)
    donate(SOL//2)
    another=mint(alice,7,SOL,SOL)
    assert value(reserve,128)==3*SOL//2 and value(another,80)==SOL
    take(alice,7,SOL)
    assert cash()==value(reserve,128)==SOL//2
    print("A complete trading loss retired the old generation. Fresh capital and donations made during an empty pool could not be captured by old or new receipts.")
    # A second deposit by the same wallet receives a distinct timestamp and basis.
    at(1120,5600)
    first_gain=mint(alice,8,SOL,SOL)
    earned=enter(3,SOL,9)
    at(1230,5610)
    publish(1180,200)
    resolve(earned,9)
    exit_order(earned,10)
    at(1360,5630)
    publish(1310,100)
    resolve(earned,10)
    assert value(reserve,136)==0 and cash()==2*SOL
    # 1/3 of the preceding gain belongs to the preexisting unowned stake.
    assert cash()*value(first_gain,80)//value(reserve,128)==4*SOL//3
    at(1370,5700)
    new_gain=mint(alice,9,4*SOL//10,3*SOL//10)
    assert value(new_gain,96)==START+5700 and value(first_gain,96)==START+5600
    before_gain=cash()*value(first_gain,80)//value(reserve,128)
    take(alice,8,SOL+1,reject=6)
    take(alice,8,SOL)
    assert value(first_gain,88)==0 and value(new_gain,88)==4*SOL//10
    at(1380,9199)
    take(alice,8,1,reject=6)
    at(1381,9200)
    payout=cash()*value(first_gain,80)//value(reserve,128)
    assert payout==before_gain-SOL and payout>0
    take(alice,8,payout)
    donate(SOL)
    take(alice,9,4*SOL//10+1,reject=6)
    # A missed entry refunds the stake, including LP locked-collateral accounting.
    cash_before=cash()
    missing=enter(4,SOL//10,11)
    assert value(reserve,136)==SOL//10 and cash()==cash_before-SOL//10
    at(1610,9300)
    resolve(missing,11)
    assert value(reserve,136)==0 and cash()==cash_before and removed(missing)
    print("A trader loss funded LP gains, locked until the exact hour. A second deposit by the same wallet kept its own lock. A missed entry released the full matched collateral.")
    # Deliberately make a single share worth a full SOL, exposing integer rounding.
    def new_pool(owner):
        nonlocal reserve,market
        reserve=pda(b"reserve",owner.pubkey())
        market=pda(b"market",owner.pubkey(),target)
        send(instruction(9,[signer(owner),writable(reserve),meta(SYSTEM)],bytes(feed.pubkey())+u64(SOL)),owner)
        send(instruction(0,[signer(admin),writable(market),meta(reserve),meta(SYSTEM)],bytes(target)),admin)
        activate(owner)
        close_lot(owner,0)

    at(1650,10000)
    new_pool(bob)
    tiny=mint(alice,1,2,2)
    lot_rent=svm.get_balance(tiny)
    donate(2*SOL-2)
    at(1651,10500)
    fractional=mint(bob,2,7*SOL//4,1)
    assert cash()==3*SOL and value(reserve,128)==3
    assert value(fractional,112)==3*SOL//4 and svm.get_balance(fractional)==lot_rent+3*SOL//4
    take(bob,2,3*SOL//4,0)
    assert value(fractional,80)==1 and value(fractional,88)==SOL and value(fractional,112)==0
    take(alice,1,1,1)
    assert value(tiny,80)==1 and value(tiny,112)==SOL-1 and value(tiny,88)==1
    assert svm.get_balance(tiny)==lot_rent+SOL-1 and cash()==2*SOL
    take(alice,1,1,0)
    assert value(tiny,80)==1 and value(tiny,112)==SOL-2 and value(tiny,88)==0
    close_lot(alice,1,reject=4)
    at(1652,13599)
    take(alice,1,1,0,reject=6)
    at(1653,13600)
    take(alice,1,SOL,1)
    assert value(tiny,80)==0 and value(tiny,112)==SOL-2 and cash()==SOL
    close_lot(alice,1,reject=4)
    take(alice,1,SOL-2,0)
    assert removed(tiny)
    donate(SOL)
    take(bob,2,SOL,1)
    assert value(fractional,80)==value(fractional,88)==0 and value(fractional,112)==SOL and cash()==0
    assert svm.get_balance(fractional)==lot_rent+SOL
    close_lot(bob,2,reject=4)
    at(1654,14099)
    take(bob,2,1,0,reject=6)
    at(1655,14100)
    before_final=svm.get_balance(bob.pubkey())
    take(bob,2,SOL,0)
    assert removed(fractional) and svm.get_balance(bob.pubkey())-before_final==SOL+lot_rent
    print("At 1 SOL per share, both mint and burn change remained the holder's SOL. Early principal withdrawal could burn the last share without losing a lamport of locked profit. Closing a receipt could not release it early.")

    at(1820,15000)
    new_pool(alice)
    orphan=mint(alice,1,2,2)
    donate(SOL-2)
    take(alice,1,1,1)
    assert value(orphan,80)==1 and value(orphan,112)==SOL//2-1 and cash()==SOL//2
    publish(1770,100)
    wipe=enter(0,SOL//2,15)
    at(2000,15020)
    publish(1960,100)
    resolve(wipe,15)
    exit_order(wipe,16)
    at(2110,15050)
    publish(2070,200)
    resolve(wipe,16)
    assert cash()==value(reserve,136)==0 and value(reserve,128)==1
    replay=mint(bob,2,SOL,SOL)
    assert value(replay,104)==2 and value(orphan,104)==1
    close_lot(alice,1,reject=4)
    take(alice,1,1,0)
    assert value(orphan,80)==value(orphan,88)==0 and value(orphan,112)==SOL//2-2 and cash()==SOL
    close_lot(alice,1,reject=4)
    at(2111,18599)
    take(alice,1,1,0,reject=6)
    at(2112,18600)
    take(alice,1,SOL//2-2,0)
    assert removed(orphan) and cash()==value(reserve,128)==SOL
    print("Separately held rounding credit survived a total pool loss and generation rollover. Collection never touched the next depositor's SOL.")
    print(f"{transactions} additional signed LP transactions in LiteSVM; peak {peak} CU; {len(binary)} bytes, SHA256 {hashlib.sha256(binary).hexdigest()}")


if __name__=="__main__":
    run()



"""Execute the compiled multi-trader market on local LiteSVM with signature verification."""
import hashlib
import struct
from pathlib import Path

from solders.clock import Clock
from solders.compute_budget import set_compute_unit_limit
from solders.instruction import AccountMeta, Instruction
from solders.keypair import Keypair
from solders.litesvm import LiteSVM
from solders.pubkey import Pubkey
from solders.system_program import ID as SYSTEM, TransferParams, transfer
from solders.transaction import Transaction
from solders.transaction_metadata import FailedTransactionMetadata

PROGRAM = Pubkey.from_bytes(hashlib.sha256(b"pump-open-market-litesvm-v1").digest())
SOL = 1_000_000_000
PRICE = 1_000_000
BINARY = Path(__file__).resolve().parents[1] / "release" / "open_market.so"


def u64(*values):
    return struct.pack("<" + "Q" * len(values), *values)


def field(account, offset):
    return struct.unpack_from("<Q", account.data, offset)[0]


def meta(address, writable=False, signer=False):
    return AccountMeta(address, signer, writable)


def pda(*seeds):
    return Pubkey.find_program_address([bytes(s) for s in seeds], PROGRAM)[0]


def instruction(kind, accounts, data=b""):
    return Instruction(PROGRAM, bytes([kind]) + data, accounts)


def run():
    svm = LiteSVM().with_sigverify(True).with_blockhash_check(True)
    binary = BINARY.read_bytes()
    svm.add_program(PROGRAM, binary)
    payer, admin, oracle, alice, bob, new_admin, second_oracle = [Keypair() for _ in range(7)]
    for wallet in (payer, admin, oracle, alice, bob, new_admin, second_oracle):
        assert not isinstance(svm.airdrop(wallet.pubkey(), 4 * SOL), FailedTransactionMetadata)

    reserve = pda(b"reserve", admin.pubkey())
    trader_a = Pubkey.from_string("2S8i21U1QFhTcWeRJNMXib6Spejg7bj3G71j5TANbzuv")
    trader_b = Pubkey.new_unique()
    a, b = [pda(b"market", admin.pubkey(), trader) for trader in (trader_a, trader_b)]
    total = 0
    peak_compute_units = 0

    def send(ix, *signers, reject=None):
        nonlocal total, peak_compute_units
        total += 1
        tx = Transaction.new_signed_with_payer([set_compute_unit_limit(190_000 + total), ix],
            payer.pubkey(), [payer, *signers], svm.latest_blockhash())
        result = svm.send_transaction(tx)
        if reject is None:
            assert not isinstance(result, FailedTransactionMetadata), (total, str(result))
            assert result.signature() == tx.signatures[0]
            peak_compute_units = max(peak_compute_units, result.compute_units_consumed())
        else:
            assert isinstance(result, FailedTransactionMetadata), (total, "unexpected success")
            logs = "\n".join(result.meta().logs())
            assert "custom program error: " + hex(reject) in logs, (total, logs)

    def clock(slot):
        svm.warp_to_slot(slot)
        svm.set_clock(Clock(slot, 0, 0, 0, 0))

    def w(key):
        return meta(key, True)

    def signer(wallet):
        return meta(wallet.pubkey(), True, True)

    def epoch_address(market, epoch):
        return pda(b"observation", market, u64(epoch))

    def position(market, owner, nonce):
        return pda(b"position", market, owner.pubkey(), u64(nonce))

    def publish(market, slot, price, signer_wallet=oracle, observation=None, reject=None):
        address = observation or epoch_address(market, slot // 128)
        ix = instruction(1, [signer(signer_wallet), w(market), w(address), meta(reserve)], u64(slot, price*PRICE))
        send(ix, signer_wallet, reject=reject)

    def deposit(amount):
        send(transfer(TransferParams(from_pubkey=admin.pubkey(), to_pubkey=reserve, lamports=amount)), admin)

    def open_order(market, owner, nonce, amount, side, epoch, low=1, high=10_000, reject=None):
        pos = position(market, owner, nonce)
        ix = instruction(2, [signer(owner), w(market), w(pos), w(epoch_address(market,epoch)), meta(SYSTEM), w(reserve)],
                         bytes([side]) + u64(nonce, amount, epoch, low*PRICE, high*PRICE))
        send(ix, owner, reject=reject)
        return pos

    def close(market, owner, pos, epoch, reject=None):
        ix = instruction(3, [signer(owner), w(market), w(pos), w(epoch_address(market,epoch)), meta(SYSTEM), w(reserve)], u64(epoch))
        send(ix, owner, reject=reject)

    def resolve(market, owner, pos, epoch, rent_payer=None, reject=None):
        ix = instruction(4, [w(market), w(pos), w(epoch_address(market,epoch)), w(owner.pubkey()),
            w((rent_payer or owner).pubkey()), w(reserve)])
        send(ix, reject=reject)

    def unwind(market, owner, pos, reject=None):
        send(instruction(5, [w(market), w(pos), w(owner.pubkey()), w(reserve)]), reject=reject)

    def withdraw(owner, amount, reject=None):
        send(instruction(6, [signer(owner), w(reserve)], u64(amount)), owner, reject=reject)

    def configure(owner, feed, cap, reject=None):
        send(instruction(7, [signer(owner), w(reserve)], bytes(feed.pubkey()) + u64(cap)), owner, reject=reject)

    def free():
        return svm.get_balance(reserve) - field(svm.get_account(reserve),112)

    def count():
        return field(svm.get_account(reserve),120)

    def closed(key):
        account = svm.get_account(key)
        return account is None or account.lamports == 0

    clock(148)
    cap = 50_000_000
    init = instruction(9, [signer(admin), w(reserve), meta(SYSTEM)], bytes(oracle.pubkey()) + u64(cap))
    send(init, admin)
    assert svm.get_account(reserve).data[:8] == b"PVOVLT01"
    assert len(svm.get_account(reserve).data) == 128 and free() == 0
    send(init, admin, reject=2)
    for target, market in [(trader_a, a), (trader_b, b)]:
        send(instruction(0, [signer(bob), w(market), meta(reserve), meta(SYSTEM)], bytes(target)), bob)
        data = svm.get_account(market).data
        assert data[:8] == b"PVOPEN01" and data[40:72] == bytes(target) and data[72:104] == bytes(reserve)
        open_order(market, alice, 0, cap, 1, 2, reject=6)
        publish(market,100,100 if market == a else 200)
    publish(a,100,101,reject=5)  # same source epoch is immutable
    publish(a,147,99,reject=6)  # signer cannot use an unfinalized-age source
    publish(b,100,99,signer_wallet=alice,reject=3)
    open_order(a,alice,0,cap,1,2,reject=9)
    deposit(2*cap)
    open_order(a,alice,0,cap+1,1,2,reject=7)
    open_order(a,alice,0,cap,1,1,reject=6)  # an already known epoch cannot be selected
    first = open_order(a,alice,0,cap,1,2)
    second = open_order(b,bob,0,cap,2,2)
    open_order(a,alice,1,cap,1,2,reject=9)
    withdraw(admin,1,reject=9)
    assert free() == 0 and count() == 2
    assert svm.get_balance(first) == field(svm.get_account(first),112) + 2*cap
    assert svm.get_balance(second) == field(svm.get_account(second),112) + 2*cap
    assert svm.get_account(first).data[:8] == b"PVOPOS01"
    resolve(a,alice,first,2,reject=6)
    close(a,alice,first,2,reject=4)
    clock(310)
    publish(a,270,100,observation=epoch_address(b,2),reject=2)
    publish(a,270,100)
    publish(b,270,200)
    resolve(a,alice,first,2)
    resolve(b,bob,second,2)
    assert svm.get_account(first).data[105] == 2 and field(svm.get_account(first),88) == 100*PRICE
    assert closed(epoch_address(a,2))
    close(a,bob,first,3,reject=3)
    close(a,alice,first,3)
    close(b,bob,second,3)
    clock(450)
    publish(a,400,150)
    resolve(b,bob,second,3,reject=6)
    clock(580)
    publish(a,520,300)
    publish(b,520,150)
    # A late resolver must use the originally requested accepted price even
    # after a newer price. The missed B epoch pays its committed 200 fallback.
    alice_before, bob_before = svm.get_balance(alice.pubkey()), svm.get_balance(bob.pubkey())
    observed_rent = svm.get_balance(epoch_address(a,3))
    position_rent = field(svm.get_account(first),112)
    resolve(a,alice,first,3)
    assert svm.get_balance(alice.pubkey())-alice_before == 75_000_000+position_rent+observed_rent
    resolve(b,bob,second,3)
    assert svm.get_balance(bob.pubkey())-bob_before == cap+position_rent+observed_rent
    assert free() == 75_000_000 and count() == 0 and closed(first) and closed(second)
    open_order(a,alice,0,1,1,5,reject=4)  # a consumed global nonce cannot recreate an old PDA

    # Two customers share one target observation account. An invalid entry
    # bound refunds the principal; only the final reference returns its rent.
    limited = open_order(a,alice,1,30_000_000,2,5,150,160)
    live = open_order(a,bob,2,30_000_000,1,5)
    assert field(svm.get_account(epoch_address(a,5)),80) == 2
    clock(700)
    publish(a,655,300)
    resolve(a,bob,live,5,bob,reject=2)
    resolve(a,alice,limited,5)
    assert closed(limited) and field(svm.get_account(epoch_address(a,5)),80) == 1
    alice_before = svm.get_balance(alice.pubkey())
    resolve(a,bob,live,5,alice)
    assert svm.get_balance(alice.pubkey())-alice_before == observed_rent
    assert free() == 45_000_000 and count() == 1
    withdraw(admin,free())
    withdraw(admin,1,reject=9)
    assert free() == 0
    close(a,bob,live,6)
    clock(830)
    publish(a,780,900)
    clock(940)
    publish(a,900,1)
    clock(5100)
    unwind(a,bob,live,reject=4)  # a published exit must win over an outage unwind
    publish(a,5050,25,reject=4)
    bob_before = svm.get_balance(bob.pubkey())
    resolve(a,bob,live,6)
    assert svm.get_balance(bob.pubkey())-bob_before == 60_000_000+position_rent+observed_rent
    assert count() == 0 and free() == 0
    publish(a,5050,25)

    # Outage recovery of a normally open position uses the last signed mark.
    deposit(cap)
    publish(b,5050,200)
    short = open_order(b,alice,1,cap,2,40)
    clock(5200)
    publish(b,5150,200)
    resolve(b,alice,short,40)
    unwind(b,alice,short,reject=6)
    clock(5390)
    publish(b,5340,500)
    clock(9500)
    alice_before = svm.get_balance(alice.pubkey())
    unwind(b,alice,short)
    assert svm.get_balance(alice.pubkey())-alice_before == position_rent
    assert count() == 0 and free() == 2*cap
    # A miss on entry unlocks both sides once the target epoch's publication window ends.
    publish(b,9450,200)
    missing=open_order(b,alice,2,cap,1,75)
    clock(9800)
    resolve(b,alice,missing,75)
    assert closed(missing) and free() == 2*cap

    configure(alice,oracle,0,reject=3)
    configure(admin,second_oracle,0)
    publish(a,9750,25,reject=3)
    publish(a,9750,25,signer_wallet=second_oracle)
    open_order(a,bob,3,cap,1,77,reject=7)
    send(instruction(8,[signer(admin),w(reserve),signer(new_admin)]),admin,new_admin)
    withdraw(admin,1,reject=3)
    withdraw(new_admin,free())
    assert free() == 0 and svm.get_balance(reserve) == field(svm.get_account(reserve),112)
    # Exercise the public 5 SOL short with one real local signature, five opens,
    # and the release's default transaction compute budget.
    configure(new_admin,second_oracle,SOL)
    for wallet in (alice,bob):
        assert not isinstance(svm.airdrop(wallet.pubkey(),8*SOL),FailedTransactionMetadata)
    send(transfer(TransferParams(from_pubkey=bob.pubkey(),to_pubkey=reserve,lamports=5*SOL-1)),bob)
    nonce=field(svm.get_account(a),144)
    batch_positions=[position(a,alice,nonce+i) for i in range(5)]
    order=[instruction(2,[signer(alice),w(a),w(pos),w(epoch_address(a,77)),meta(SYSTEM),w(reserve)],
                       bytes([2])+u64(nonce+i,SOL,77,24*PRICE,26*PRICE)) for i,pos in enumerate(batch_positions)]
    def send_batch():
        tx=Transaction.new_signed_with_payer(order,alice.pubkey(),[alice],svm.latest_blockhash())
        assert len(bytes(tx))<=1232
        return svm.send_transaction(tx)
    result=send_batch()
    assert isinstance(result,FailedTransactionMetadata) and "0x9" in str(result.meta().logs())
    assert free()==5*SOL-1 and count()==0 and all(closed(p) for p in batch_positions)
    send(transfer(TransferParams(from_pubkey=bob.pubkey(),to_pubkey=reserve,lamports=1)),bob)
    svm.expire_blockhash()
    assert not isinstance(send_batch(),FailedTransactionMetadata)
    assert free()==0 and count()==5
    clock(9950)
    publish(a,9890,25,signer_wallet=second_oracle)
    for pos in batch_positions:
        resolve(a,alice,pos,77)
        close(a,alice,pos,78)
    clock(10080)
    publish(a,10025,20,signer_wallet=second_oracle)
    before=svm.get_balance(alice.pubkey())
    for pos in batch_positions:
        resolve(a,alice,pos,78)
    assert free()==4*SOL and count()==0 and all(closed(p) for p in batch_positions)
    assert svm.get_balance(alice.pubkey())-before==6*SOL+5*position_rent+observed_rent
    print("5 SOL short opened atomically and settled for 6 SOL plus rent after a 20% decline. An underfunded batch rolled back.")
    before_vault=free()
    loss_pos=open_order(a,alice,nonce+5,SOL,2,79)
    clock(10200)
    publish(a,10140,20,signer_wallet=second_oracle)
    resolve(a,alice,loss_pos,79)
    close(a,alice,loss_pos,80)
    clock(10335)
    publish(a,10270,25,signer_wallet=second_oracle)
    before=svm.get_balance(alice.pubkey())
    resolve(a,alice,loss_pos,80)
    assert free()==before_vault+SOL//4 and count()==0
    assert svm.get_balance(alice.pubkey())-before==3*SOL//4+position_rent+observed_rent
    print("A 1 SOL short settled at a 25% loss. The reserve gained exactly 0.25 SOL in settlement.")
    print(f"{total} signed transactions checked in LiteSVM; peak {peak_compute_units} CU; "
          f"binary {len(binary)} bytes, SHA256 {hashlib.sha256(binary).hexdigest()}")
    print(f"Reserve rent {field(svm.get_account(reserve),112)}, market rent {svm.get_balance(a)}, "
          f"position rent {position_rent}, observation rent {observed_rent} lamports in this VM.")


if __name__ == "__main__":
    run()

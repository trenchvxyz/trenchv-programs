"""Signed settlement, migration and owner-payment tests against the release ELF."""
import hashlib
from pathlib import Path

import litesvm_reserve_lp as v2
from litesvm_open_market import (
    SYSTEM, PROGRAM, SOL, PRICE, Clock, FailedTransactionMetadata, Keypair, LiteSVM,
    Pubkey, Transaction, TransferParams, field, instruction, meta, pda,
    set_compute_unit_limit, transfer, u64,
)

BINARY = Path(__file__).resolve().parents[1] / "release" / "open_market_claims.so"
START = 1_800_000_000


class Pool:
    def __init__(self, binary, initial):
        self.svm = LiteSVM().with_sigverify(True).with_blockhash_check(True)
        self.svm.add_program(PROGRAM, binary)
        self.payer, self.owner, self.trader, self.provider, self.oracle = [Keypair() for _ in range(5)]
        for wallet in (self.payer, self.owner, self.trader, self.provider, self.oracle):
            assert not isinstance(self.svm.airdrop(wallet.pubkey(), 50*SOL), FailedTransactionMetadata)
        self.count = self.peak = 0
        self.reserve = pda(b'reserve', self.owner.pubkey())
        self.target = Pubkey.new_unique()
        self.market = pda(b'market', self.owner.pubkey(), self.target)
        self.clock(180)
        self.send(instruction(9,[self.signer(self.owner),self.w(self.reserve),meta(SYSTEM)],
                              bytes(self.oracle.pubkey())+u64(SOL)),self.owner)
        self.send(instruction(0,[self.signer(self.owner),self.w(self.market),meta(self.reserve),meta(SYSTEM)],
                              bytes(self.target)),self.owner)
        if initial:
            self.donate(initial)
        self.send(instruction(10,[self.signer(self.owner),self.w(self.reserve),self.w(self.lot(self.owner,0)),meta(SYSTEM)]),self.owner)

    @staticmethod
    def w(address):
        return meta(address,True)

    @staticmethod
    def signer(wallet):
        return meta(wallet.pubkey(),True,True)

    def clock(self,slot,second=None):
        self.svm.warp_to_slot(slot)
        self.svm.set_clock(Clock(slot,0,0,0,START+(slot if second is None else second)))

    def send(self,ix,*signers,reject=None):
        self.count+=1
        instructions=ix if isinstance(ix,list) else [ix]
        tx=Transaction.new_signed_with_payer([set_compute_unit_limit(250000+self.count),*instructions],
            self.payer.pubkey(),[self.payer,*signers],self.svm.latest_blockhash())
        assert len(bytes(tx))<=1232
        result=self.svm.send_transaction(tx)
        if reject is None:
            assert not isinstance(result,FailedTransactionMetadata), (self.count,str(result))
            self.peak=max(self.peak,result.compute_units_consumed())
        else:
            assert isinstance(result,FailedTransactionMetadata), (self.count,'unexpected success')
            assert 'custom program error: '+hex(reject) in '\n'.join(result.meta().logs()), (self.count,str(result))

    def lot(self,wallet,n):
        return pda(b'lp-lot',self.reserve,wallet.pubkey(),u64(n))

    def val(self,address,offset):
        return field(self.svm.get_account(address),offset)

    def cash(self):
        return self.svm.get_balance(self.reserve)-self.val(self.reserve,112)

    def donate(self,amount):
        self.send(transfer(TransferParams(from_pubkey=self.owner.pubkey(),to_pubkey=self.reserve,lamports=amount)),self.owner)

    def activate(self,reject=None):
        self.send(instruction(14,[self.signer(self.owner),self.w(self.reserve),self.w(self.lot(self.owner,0)),meta(SYSTEM)]),
                  self.owner,reject=reject)

    def mint(self,op,wallet,n,amount,minimum=None,reject=None):
        self.send(instruction(op,[self.signer(wallet),self.w(self.reserve),self.w(self.lot(wallet,n)),meta(SYSTEM)],
                              u64(n,amount,amount if minimum is None else minimum)),wallet,reject=reject)

    def withdraw(self,op,wallet,n,amount,reject=None):
        self.send(instruction(op,[self.signer(wallet),self.w(self.reserve),self.w(self.lot(wallet,n))],
                              u64(n,amount,2**64-1)),wallet,reject=reject)

    def publish(self,slot,price):
        self.clock(slot+40)
        self.send(instruction(1,[self.signer(self.oracle),self.w(self.market),self.w(self.obs(slot//128)),
                                 meta(self.reserve)],u64(slot,price*PRICE)),self.oracle)

    def obs(self,epoch):
        return pda(b'observation',self.market,u64(epoch))

    def pos(self,n):
        return pda(b'position',self.market,self.trader.pubkey(),u64(n))

    def open(self,op,n,epoch,side=1,amount=SOL):
        return instruction(op,[self.signer(self.trader),self.w(self.market),self.w(self.pos(n)),self.w(self.obs(epoch)),
                               meta(SYSTEM),self.w(self.reserve)],bytes([side])+u64(n,amount,epoch,PRICE,1000*PRICE))

    def resolve(self,n,epoch,reject=None):
        self.send(instruction(4,[self.w(self.market),self.w(self.pos(n)),self.w(self.obs(epoch)),
                self.w(self.trader.pubkey()),self.w(self.trader.pubkey()),self.w(self.reserve)]),reject=reject)

    def close(self,n,epoch):
        self.send(instruction(3,[self.signer(self.trader),self.w(self.market),self.w(self.pos(n)),self.w(self.obs(epoch)),
                                meta(SYSTEM),self.w(self.reserve)],u64(epoch)),self.trader)

    def payment(self,n,payer,amount,surplus,to=None):
        return instruction(18,[self.signer(payer),self.w(self.reserve),meta(self.market),self.w(self.pos(n)),
                              self.w(to or self.trader.pubkey()),meta(SYSTEM)],u64(n,amount,surplus))

    def closed(self,address):
        account=self.svm.get_account(address)
        return account is None or account.lamports==0


def run():
    # The upgraded executable must still honor old tickets and all v2 receipts.
    v2.BINARY=BINARY
    v2.run()
    binary=BINARY.read_bytes()
    seed=SOL//200
    s=Pool(binary,seed)
    s.publish(140,100)
    s.send(s.open(20,0,2),s.trader,reject=4)
    s.send(s.open(2,0,2,amount=seed),s.trader)
    s.activate(reject=4)
    s.clock(500)
    s.resolve(0,2)
    s.activate()
    assert s.svm.get_account(s.reserve).data[:8]==b'PVOVLT03'
    assert s.svm.get_account(s.lot(s.owner,0)).data[:8]==b'PVOLP002'
    assert s.val(s.reserve,160)==seed==s.cash() and s.val(s.reserve,176)==0
    s.activate(reject=4)
    s.mint(11,s.provider,1,SOL,reject=4)
    s.mint(15,s.provider,1,5*SOL)
    assert s.val(s.reserve,160)==5*SOL+seed
    s.withdraw(12,s.provider,1,SOL,reject=2)
    s.publish(520,100)
    s.send(s.open(2,1,5),s.trader,reject=4)
    positions=range(1,6)
    s.send([s.open(20,n,5) for n in positions],s.trader)
    assert s.cash()==seed and s.val(s.reserve,136)==5*SOL
    s.withdraw(16,s.provider,1,SOL,reject=9)
    s.publish(660,100)
    for n in positions:
        s.resolve(n,5)
        s.close(n,6)
    position_rent=s.val(s.pos(1),112)
    observation_rent=s.svm.get_balance(s.obs(6))
    s.publish(790,120)
    before=s.svm.get_balance(s.trader.pubkey())
    for n in positions:
        s.resolve(n,6)
    assert s.svm.get_balance(s.trader.pubkey())-before==5*SOL+observation_rent
    assert s.cash()==5*SOL+seed and s.val(s.reserve,168)==SOL and s.val(s.reserve,136)==0
    for n in positions:
        account=s.svm.get_account(s.pos(n))
        assert account.data[:8]==b'PVODEBT1' and account.data[105]==5 and account.lamports==position_rent
        assert field(account,72)==n and field(account,96)==SOL//5 and field(account,128)==120*PRICE
    s.resolve(1,6,reject=2)
    s.send(s.payment(1,s.provider,SOL//5,0),s.provider,reject=3)
    s.send(s.payment(1,s.owner,SOL//5,SOL//5),s.owner,reject=9)
    s.send(s.payment(1,s.owner,SOL//5,0,to=s.provider.pubkey()),s.owner,reject=2)
    s.send(s.payment(1,s.owner,SOL//5-1,0),s.owner,reject=7)
    assert s.val(s.reserve,168)==SOL
    # Require public capacity to recover immediately after settlement even
    # while the owner's IOUs remain outstanding.
    s.send([s.open(20,n,7,side=2) for n in range(6,11)],s.trader)
    assert s.val(s.reserve,136)==5*SOL and s.val(s.reserve,168)==SOL
    before=s.svm.get_balance(s.trader.pubkey()); owner_before=s.svm.get_balance(s.owner.pubkey())
    for n in positions:
        s.send(s.payment(n,s.owner,SOL//5,0),s.owner)
    assert s.svm.get_balance(s.trader.pubkey())-before==SOL+5*position_rent
    assert owner_before-s.svm.get_balance(s.owner.pubkey())==SOL and s.val(s.reserve,168)==0
    s.send(s.payment(1,s.owner,SOL//5,0),s.owner,reject=2)
    print('5 SOL long (five positions), index 100 to 120: 5 SOL immediately returned plus observation rent. '
          '1 SOL claim total. Owner paid exactly 1 SOL across five claims; claim rent returned to the trader.')
    s.publish(920,100)
    for n in range(6,11):
        s.resolve(n,7)
        s.close(n,8)
    s.publish(1050,125)
    before=s.svm.get_balance(s.trader.pubkey())
    for n in range(6,11):
        s.resolve(n,8)
    assert s.svm.get_balance(s.trader.pubkey())-before==375*SOL//100+5*position_rent+observation_rent
    assert s.cash()==5*SOL+seed+125*SOL//100 and s.val(s.reserve,168)==0
    s.withdraw(16,s.provider,1,5*SOL+1,reject=7)
    before=s.svm.get_balance(s.provider.pubkey())
    rent=s.svm.get_balance(s.lot(s.provider,1))
    s.withdraw(16,s.provider,1,5*SOL)
    assert s.svm.get_balance(s.provider.pubkey())-before==5*SOL+rent
    assert s.val(s.reserve,160)==seed and s.cash()==seed+125*SOL//100
    # A long from 125 to 250 earns 1 SOL. Mixed payment can use only the
    # reviewed 0.4 SOL of surplus and must debit the owner's remaining 0.6 SOL.
    s.send(s.open(20,11,9),s.trader)
    s.publish(1170,125); s.resolve(11,9); s.close(11,10)
    s.publish(1310,250); s.resolve(11,10)
    before=s.svm.get_balance(s.owner.pubkey())
    s.send(s.payment(11,s.owner,SOL,4*SOL//10),s.owner)
    assert before-s.svm.get_balance(s.owner.pubkey())==6*SOL//10
    assert s.val(s.reserve,168)==0 and s.cash()==seed+85*SOL//100
    s.send(s.open(20,12,11,side=2,amount=4*SOL//5),s.trader)
    s.publish(1440,100); s.resolve(12,11); s.close(12,12)
    s.publish(1560,50); s.resolve(12,12)
    before=s.svm.get_balance(s.provider.pubkey())
    s.send(s.payment(12,s.provider,4*SOL//10,4*SOL//10),s.provider)
    assert s.val(s.reserve,168)==0 and s.svm.get_balance(s.provider.pubkey())==before
    assert s.cash()==seed+45*SOL//100 and s.val(s.reserve,160)==seed
    print('A losing 5 SOL short credited exactly 1.25 SOL to shared cash. The 5 SOL depositor withdrew exactly '
          '5 SOL plus rent. Owner-plus-surplus and permissionless surplus-only payments matched exact signed terms.')

    # No legacy holder can block activation. Their free equity and unvested
    # gains remain isolated; new users and owners cannot consume those lamports.
    old=Pool(binary,SOL)
    old.mint(11,old.provider,1,SOL)
    old.donate(SOL)
    old.activate()
    assert old.val(old.reserve,176)==3*SOL and old.val(old.reserve,160)==0
    assert old.svm.get_account(old.lot(old.owner,0)).data[:8]==b'PVOLP001'
    old.publish(150,100)
    old.send(old.open(20,0,2),old.trader,reject=9)
    old.mint(15,old.trader,2,SOL)
    old.send(old.open(20,0,2),old.trader)
    old.withdraw(12,old.provider,1,SOL+1,reject=6)
    old.withdraw(12,old.provider,1,SOL)
    old.clock(600,4000)
    old.resolve(0,2)
    old.withdraw(12,old.provider,1,SOL//2-1)
    old.withdraw(12,old.owner,0,15*SOL//10)
    assert old.val(old.reserve,176)<=1 and old.cash()==SOL+old.val(old.reserve,176)
    old.withdraw(16,old.trader,2,SOL)
    print('Legacy partial redemption and exact one-hour unlocking remain functional against frozen legacy equity '
          'while a v3 position is open; new trading uses only new collateral.')
    # Both the frozen fallback at a missed exit epoch and a long oracle outage
    # close through the same principal-only settlement. Neither needs the
    # payer to come online and neither can convert an IOU back into v2 payout.
    recovery=Pool(binary,5*SOL)
    recovery.activate()
    recovery.publish(140,100)
    recovery.send([recovery.open(20,n,2) for n in (0,1)],recovery.trader)
    recovery.publish(290,100)
    recovery.resolve(0,2); recovery.resolve(1,2)
    recovery.publish(410,150)
    recovery.close(0,4)
    recovery.clock(704)
    recovery.resolve(0,4)
    assert recovery.val(recovery.pos(0),96)==SOL//2
    assert recovery.val(recovery.pos(0),128)==150*PRICE
    recovery.clock(4600)
    outage=instruction(5,[recovery.w(recovery.market),recovery.w(recovery.pos(1)),
                           recovery.w(recovery.trader.pubkey()),recovery.w(recovery.reserve)])
    recovery.send(outage)
    assert recovery.val(recovery.pos(1),96)==SOL//2 and recovery.val(recovery.reserve,168)==SOL
    assert recovery.cash()==5*SOL and recovery.val(recovery.reserve,136)==0
    # The owner may repay even when the order cap is paused and the index stale.
    recovery.send(instruction(7,[recovery.signer(recovery.owner),recovery.w(recovery.reserve)],
                               bytes(recovery.oracle.pubkey())+u64(0)),recovery.owner)
    recovery.donate(SOL//2)
    recovery.send(recovery.payment(0,recovery.trader,SOL//2,SOL//2),recovery.trader)
    recovery.send(recovery.payment(1,recovery.owner,SOL//2,0),recovery.owner)
    assert recovery.val(recovery.reserve,168)==0 and recovery.cash()==5*SOL
    print('Missed exit/outage winners both received principal immediately and their correct historic-price claim. '
          'Payments still succeeded with a stale oracle and paused order cap.')
    print(f'{s.count+old.count+recovery.count} additional signed v3 transactions, peak {max(s.peak,old.peak,recovery.peak)} CU. '
          f'{len(binary)} bytes, SHA256 {hashlib.sha256(binary).hexdigest()}')


if __name__=='__main__':
    run()

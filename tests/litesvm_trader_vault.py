"""Execute the compiled share vault and real SPL Token CPIs with throwaway LiteSVM accounts."""
from pathlib import Path
import sys
from struct import pack, unpack_from
from solders.account import Account
from solders.instruction import AccountMeta, Instruction
from solders.keypair import Keypair
from solders.litesvm import LiteSVM
from solders.pubkey import Pubkey
from solders.token import ID as TOKEN
from solders.system_program import ID as SYSTEM
from solders.transaction import Transaction
from solders.transaction_metadata import FailedTransactionMetadata

TOKEN22=Pubkey.from_string('TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb')
coin_program=TOKEN22 if '--token22' in sys.argv else TOKEN
vm=LiteSVM().with_sigverify(True)
program=Pubkey.new_unique()
vm.add_program(program,(Path(__file__).resolve().parents[1]/'release'/'trader_vault.so').read_bytes())
holder, other, manager, maker = [Keypair() for _ in range(4)]
for signer in (holder,other,manager,maker):
    vm.airdrop(signer.pubkey(),2_000_000_000)
target=Pubkey.from_string('2S8i21U1QFhTcWeRJNMXib6Spejg7bj3G71j5TANbzuv')
usdc=Pubkey.from_string('EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v')
state=Pubkey.find_program_address([b'trader-vault',bytes(manager.pubkey()),bytes(target)],program)[0]
share=Pubkey.find_program_address([b'trader-share',bytes(state)],program)[0]
config=Pubkey.find_program_address([b'mirror-config',bytes(manager.pubkey())],program)[0]
coin=Pubkey.new_unique()
u=lambda *n:pack('<'+'Q'*len(n),*n)
def fixture(key,data,owner=TOKEN):
    vm.set_account(key,Account(vm.minimum_balance_for_rent_exemption(len(data)),bytes(data),owner,False,0))
def mint(key,authority,supply=0):
    data=bytearray(82);data[:4]=pack('<I',1);data[4:36]=bytes(authority);data[36:44]=u(supply)
    data[44:46]=bytes([6,1]);fixture(key,data,coin_program if key==coin else TOKEN)
def tok(m,owner,n=0):
    key=Pubkey.new_unique()
    data=bytearray(165);data[:32]=bytes(m);data[32:64]=bytes(owner);data[64:72]=u(n);data[108]=1
    fixture(key,data,coin_program if m==coin else TOKEN);return key
def bal(key):return unpack_from('<Q',vm.get_account(key).data,64)[0]
def supply():return unpack_from('<Q',vm.get_account(share).data,36)[0]
mint(usdc,manager.pubkey(),200_000_000);mint(coin,manager.pubkey(),100_000_000)
cash,assets=tok(usdc,state),tok(coin,state)
h_cash,h_sh,h_coin=tok(usdc,holder.pubkey(),100_000_000),tok(share,holder.pubkey()),tok(coin,holder.pubkey())
o_cash,o_sh=tok(usdc,other.pubkey(),100_000_000),tok(share,other.pubkey())
m_cash,m_coin=tok(usdc,maker.pubkey()),tok(coin,maker.pubkey(),100_000_000)
def w(k):return AccountMeta(k,False,True)
def r(k):return AccountMeta(k,False,False)
def sig(k):return AccountMeta(k.pubkey(),True,True)
def send(op,accounts,data,signers,ok=True,before=()):
    vm.expire_blockhash()
    ix=Instruction(program,bytes([op])+data,accounts)
    tx=Transaction.new_signed_with_payer([*before,ix],signers[0].pubkey(),signers,vm.latest_blockhash())
    result=vm.send_transaction(tx)
    assert isinstance(result,FailedTransactionMetadata)!=ok,str(result)
    return result
send(12,[sig(manager),w(config),r(SYSTEM)],bytes(manager.pubkey()),[manager])
setup=[sig(holder),r(manager.pubkey()),w(state),w(share),r(usdc),w(cash),r(SYSTEM),r(TOKEN),r(config)]
send(0,setup,bytes(target),[holder]);send(0,setup,bytes(target),[holder],False)
def in_kind(op,n,limits,legs,ok=True,before=()):
    accts=[sig(holder),w(state) if op==1 else r(state),w(share),w(h_sh),r(TOKEN)]
    for v,user in legs:accts.extend([w(v),w(user)])
    accts.append(r(TOKEN22))
    send(op,accts,u(n,*limits),[holder],ok,before)
in_kind(1,50_000_000,[50_000_000],[(cash,h_cash)])
assert (bal(cash),bal(h_sh),supply())==(50_000_000,50_000_000,50_000_000)
def swap(op,n,cap,pay,get,ok=True,authority=manager):
    accts=[sig(authority),w(state),sig(maker),w(cash),w(assets),w(m_cash),w(m_coin),r(coin),r(TOKEN),r(share),r(TOKEN22)]
    send(op,accts,bytes([1])+u(n,vm.get_clock().slot,cap,pay,get),[authority,maker],ok)
floor=100_000_000_000
swap(3,1,floor,20_000_000,10_000_000,False)
vm.warp_to_slot(vm.get_clock().slot+1)
swap(3,1,floor-1,20_000_000,10_000_000,False)
swap(3,1,floor,20_000_000,10_000_000,False,other)
swap(3,1,floor,20_000_000,10_000_000)
swap(3,1,floor,20_000_000,10_000_000,False)
swap(4,2,floor-1,10_000_000,10_000_000,False)
assert (bal(cash),bal(assets))==(30_000_000,10_000_000)
# Sell then buy back through an atomic route. Here the middle delivery uses the
# real SPL transfer instruction; production inserts venue instructions instead.
ix_sysvar=Pubkey.from_string('Sysvar1nstructions1111111111111111111111111')
def routed(buy,seq,pay,get,delivered,finish=True,wrong=False):
    op=8 if buy else 9
    accts=[sig(manager),w(state),sig(maker),w(cash),w(assets),w(m_cash),w(m_coin),r(coin),r(TOKEN),r(share),r(TOKEN22),r(ix_sysvar)]
    payload=bytes([1])+u(seq,vm.get_clock().slot,floor,pay,get)
    route=[Instruction(program,bytes([op])+payload,accts)]
    route.append(Instruction(coin_program if buy else TOKEN,bytes([3])+u(delivered),
                [w(m_coin if buy else m_cash),w(assets if buy else cash),sig(maker)]))
    if finish:route.append(Instruction(program,bytes([op+2])+payload[:-1]+bytes([int(wrong)]),accts))
    vm.expire_blockhash()
    tx=Transaction.new_signed_with_payer(route,manager.pubkey(),[manager,maker],vm.latest_blockhash())
    return not isinstance(vm.send_transaction(tx),FailedTransactionMetadata)
assert not routed(False,2,1_000_000,2_000_000,1_999_999)
assert not routed(False,2,1_000_000,2_000_000,2_000_000,False)
assert not routed(False,2,1_000_000,2_000_000,2_000_000,wrong=True)
assert (bal(cash),bal(assets))==(30_000_000,10_000_000)
assert routed(False,2,1_000_000,2_000_000,2_000_000)
assert routed(True,3,2_000_000,1_000_000,1_000_000)
assert (bal(cash),bal(assets))==(30_000_000,10_000_000)
# Quoted mark moves from 2 to 3 USDC/coin. NAV = (30 + 10*3)/50 = 1.20.
cash_accounts=[sig(other),r(state),w(share),w(o_sh),r(TOKEN),sig(manager),w(o_cash),w(cash),w(assets)]
def deal(op,n,minimum,ok=True):
    send(op,cash_accounts,u(n,minimum,vm.get_clock().slot,3_000_000,1_000_000),[other,manager],ok)
deal(6,12_120_000,10_000_001,False)
deal(6,12_120_000,10_000_000)
assert (bal(o_sh),supply(),bal(cash))==(10_000_000,60_000_000,42_120_000)
deal(7,10_000_000,12_000_000,False) # actual payout 11.98394 USDC
deal(7,10_000_000,11_980_000)
assert (bal(o_sh),supply())==(0,50_000_000)
remaining_cash=bal(cash)
in_kind(2,50_000_000,[remaining_cash],[(cash,h_cash)],False)
in_kind(2,50_000_000,[remaining_cash,10_000_000],[(cash,h_cash),(assets,h_coin)])
assert (bal(cash),bal(assets),bal(h_coin),supply())==(0,0,10_000_000,0)
print('Verified seed at $1, delivery of the mirror purchase, $1.20 backing, premium mint, cash redemption and full in-kind exit.')




# After the previous basket fully exits, reseed from a different wallet. The
# next holder buys a precise share quantity by supplying the current basket.
send(5,[sig(other),w(state),w(assets)],bytes([1]),[other])
send(1,[sig(other),w(state),w(share),w(o_sh),r(TOKEN),w(cash),w(o_cash),r(TOKEN22)],
     u(30_000_000,30_000_000),[other])
swap(3,4,floor,10_000_000,5_000_000,False)
vm.warp_to_slot(vm.get_clock().slot+1)
swap(3,4,floor,10_000_000,5_000_000)
assert (bal(cash),bal(assets),supply())==(20_000_000,5_000_000,30_000_000)
basket=[(cash,h_cash),(assets,h_coin)]
before=(bal(h_cash),bal(h_coin))
# The second leg is one raw unit above the wallet's cap. The first transfer
# must also roll back when the program refuses the order.
in_kind(1,3_000_000,[2_020_000,504_999],basket,False)
assert (bal(h_cash),bal(h_coin))==before and bal(h_sh)==0
in_kind(1,3_000_000,[2_020_000,505_000],basket)
assert (bal(h_cash),bal(h_coin))==(before[0]-2_020_000,before[1]-505_000)
assert (bal(h_sh),supply(),bal(cash),bal(assets))==(3_000_000,33_000_000,22_020_000,5_505_000)
print('Second holder subscribed with a 1% basket premium and no publisher or mirror signature.')

# A partial seller receives rounded-down units from both custody accounts.
# Their wallet can create its canonical coin account in the same approval.
ata_program=Pubkey.from_string('ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL')
recipient=Pubkey.find_program_address([bytes(holder.pubkey()),bytes(coin_program),bytes(coin)],ata_program)[0]
create_recipient=Instruction(ata_program,bytes([1]),[
    sig(holder),w(recipient),r(holder.pubkey()),r(coin),r(SYSTEM),r(coin_program)])
assert vm.get_account(recipient) is None
sell_legs=[(cash,h_cash),(assets,recipient)]
before=(bal(h_cash),bal(h_sh),bal(cash),bal(assets),supply(),bal(o_sh))
cash_out,coin_out=667_272,166_818
in_kind(2,1_000_000,[cash_out,coin_out+1],sell_legs,False,[create_recipient])
assert (bal(h_cash),bal(h_sh),bal(cash),bal(assets),supply(),bal(o_sh))==before
assert vm.get_account(recipient) is None
in_kind(2,1_000_000,[cash_out,coin_out],sell_legs,before=[create_recipient])
assert bal(h_cash)==before[0]+cash_out and bal(recipient)==coin_out
assert (bal(h_sh),bal(cash),bal(assets),supply(),bal(o_sh))==(
    before[1]-1_000_000,before[2]-cash_out,before[3]-coin_out,before[4]-1_000_000,before[5])
if coin_program==TOKEN22:
    assert len(vm.get_account(recipient).data)==170
print('Partial mixed-asset redemption created the receiving account and paid both quoted legs; an unmet minimum rolled back both legs and account creation.')

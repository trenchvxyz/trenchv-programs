"""Offline integration suite. Uses actual trader-share and basket programs plus SPL Token in LiteSVM."""
from pathlib import Path
from struct import pack, unpack_from
from hashlib import sha256
from solders.account import Account
from solders.instruction import AccountMeta, Instruction
from solders.keypair import Keypair
from solders.litesvm import LiteSVM
from solders.pubkey import Pubkey
from solders.token import ID as TOKEN
from solders.system_program import ID as SYSTEM
from solders.transaction import Transaction
from solders.transaction_metadata import FailedTransactionMetadata
from solders.compute_budget import set_compute_unit_limit

HERE=Path(__file__).resolve().parent
PROGRAM=Pubkey.from_string("ELKHExP7AYskyBSDEZbmNwUvv6L7ejPPn5FNmqgZM3SF")
TRADER=Pubkey.from_string("Awhz3XipqVHkFQ92CZ8VBrEByjXkowHz4CBDnb3AVwYw")
MANAGER=Pubkey.from_string("87Xx1eHxbtGj5U4j11VQMKRorKDY2A2M5QTvBJZ8YVSi")
USDC=Pubkey.from_string("EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v")
ATA=Pubkey.from_string("ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL")
TOKEN22=Pubkey.from_string("TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb")

def pda(program,*seeds):
    return Pubkey.find_program_address([bytes(seed) for seed in seeds],program)[0]

def u(*values):
    return pack('<'+'Q'*len(values),*values)

def w(k):return AccountMeta(k,False,True)
def r(k):return AccountMeta(k,False,False)
def owner(k):return AccountMeta(k,True,True)

def fixture(key,data,program):
    vm.set_account(key,Account(vm.minimum_balance_for_rent_exemption(len(data)),bytes(data),program,False,0))

def token_account(mint,authority,balance=0,key=None):
    key=key or Pubkey.new_unique()
    data=bytearray(165)
    data[:32]=bytes(mint);data[32:64]=bytes(authority);data[64:72]=u(balance);data[108]=1
    fixture(key,data,TOKEN)
    return key

def value(key,offset=64):
    return unpack_from('<Q',vm.get_account(key).data,offset)[0]

def send(program,accounts,data,signer,ok=True):
    vm.expire_blockhash()
    tx=Transaction.new_signed_with_payer([set_compute_unit_limit(600000),Instruction(program,data,accounts)],signer.pubkey(),[signer],vm.latest_blockhash())
    assert len(bytes(tx))<=1232, len(bytes(tx))
    result=vm.send_transaction(tx)
    assert isinstance(result,FailedTransactionMetadata)!=ok, str(result)
    return result

vm=LiteSVM().with_sigverify(True)
vm.add_program(PROGRAM,(HERE.parent/'release'/'basket.so').read_bytes())
vm.add_program(TRADER,(HERE.parent/'release'/'trader_vault.so').read_bytes())
alice=Keypair();bob=Keypair()
for signer in [alice,bob]:vm.airdrop(signer.pubkey(),2_000_000_000)
config=pda(TRADER,b'mirror-config',MANAGER)
fixture(config,b'TVCONFIG'+bytes(MANAGER)+bytes(Pubkey.new_unique()),TRADER)
mint=bytearray(82);mint[0:4]=pack('<I',1);mint[4:36]=bytes(MANAGER);mint[36:44]=u(1_000_000_000);mint[44:46]=bytes([6,1])
fixture(USDC,mint,TOKEN)
alice_cash=token_account(USDC,alice.pubkey(),1_000_000_000)
legs=[]
# Deposit real fixture USDC into ten actual TrenchV share vaults via their program.
for i in range(10):
    trader=Pubkey.new_unique()
    vault=pda(TRADER,b'trader-vault',MANAGER,trader)
    share=pda(TRADER,b'trader-share',vault)
    vault_cash=token_account(USDC,vault)
    send(TRADER,[owner(alice.pubkey()),r(MANAGER),w(vault),w(share),r(USDC),w(vault_cash),r(SYSTEM),r(TOKEN),r(config)],b'\x00'+bytes(trader),alice)
    alice_share=token_account(share,alice.pubkey())
    send(TRADER,[owner(alice.pubkey()),w(vault),w(share),w(alice_share),r(TOKEN),w(vault_cash),w(alice_cash),r(TOKEN22)],b'\x01'+u(20_000_000,20_000_000),alice)
    legs.append((share,vault,alice_share))

legs.sort(key=lambda leg:bytes(leg[0]))
for n in [2,10]:
    current=legs[:n]
    quantities=[100000+i*10001 for i in range(n)]
    digest=sha256(b''.join(bytes(leg[0])+u(q) for leg,q in zip(current,quantities))).digest()
    state=pda(PROGRAM,b'basket',digest)
    basket=pda(PROGRAM,b'basket-share',state)
    setup=[owner(alice.pubkey()),w(state),w(basket),r(SYSTEM),r(TOKEN)]+[r(leg[1]) for leg in current]
    data=bytes([0,n])+u(*quantities)
    send(PROGRAM,setup[:-1]+[setup[-2]],data,alice,False)
    send(PROGRAM,setup,data,alice)
    send(PROGRAM,setup,data,alice,False)
    state_bytes=vm.get_account(state).data
    assert len(state_bytes)==73+72*n and state_bytes[:9]==b'TVBASK01'+bytes([n]) and state_bytes[9:41]==digest and state_bytes[41:73]==bytes(basket)
    custodies=[token_account(m,state,key=pda(ATA,state,TOKEN,m)) for m,_,_ in current]
    for i,(m,_,_) in enumerate(current):
        entry=state_bytes[73+72*i:73+72*(i+1)]
        assert entry==bytes(m)+u(quantities[i])+bytes(custodies[i])
    a_basket=token_account(basket,alice.pubkey())
    b_basket=token_account(basket,bob.pubkey())
    a_tokens=[leg[2] for leg in current];b_tokens=[token_account(leg[0],bob.pubkey()) for leg in current]
    def exchange(op,raw,limits,user=alice,acct=None,ok=True):
        payments=a_tokens if user==alice else b_tokens
        account=acct or (a_basket if user==alice else b_basket)
        metas=[owner(user.pubkey()),r(state),w(basket),w(account),r(TOKEN)]
        for custody,source in zip(custodies,payments):metas.extend([w(custody),w(source)])
        return send(PROGRAM,metas,bytes([op])+u(raw,*limits),user,ok)
    exchange(1,100,quantities,ok=False)
    exchange(1,1_000_000,quantities[:-1]+[quantities[-1]-1],ok=False)
    assert all(value(k)==0 for k in custodies)
    exchange(1,1_000_000,quantities)
    assert value(basket,36)==1_000_000 and [value(k) for k in custodies]==quantities
    exchange(1,1_000_000,quantities,acct=b_basket,ok=False)
    # Non-even amounts require ceiling rounding on entry.
    rounded=[(q*333333+999999)//1000000 for q in quantities]
    exchange(1,333333,rounded)
    assert value(basket,36)==1_333_333
    # The basket is transferable with the normal SPL Token program.
    send(TOKEN,[w(a_basket),w(b_basket),owner(alice.pubkey())],bytes([3])+u(333333),alice)
    # Unsolicited underlying is shared with holders. Redemption requires no manager.
    send(TOKEN,[w(a_tokens[0]),w(custodies[0]),owner(alice.pubkey())],bytes([3])+u(51),alice)
    output=[value(k)*333333//1333333 for k in custodies]
    exchange(2,333333,output[:-1]+[output[-1]+1],user=bob,ok=False)
    exchange(2,333333,output,user=bob)
    assert [value(k) for k in b_tokens]==output and value(b_basket)==0
    remaining=[value(k) for k in custodies]
    exchange(2,1_000_000,remaining)
    assert all(value(k)==0 for k in custodies) and value(basket,36)==0
    print(n,'legs: setup, capped issue, transfer, third party redeem and full exit passed')

# Exact production recipe, with local funds. Create the same associated accounts
# used by the production client and exercise both programs, including the final
# five-transfer mint and full redemption back to idle USDC.
pump_five = {
    "DADDY__": "DADDY96nGXz3unXJhBzWRFgmB5kwGkEi6e7VEodneZoy",
    "gtsby": "BSWzqnWrir5s54Fa94GEwBi1CSAR1q6Nio9JGsPGFcy1",
    "cefuli": "EFmDSnRbFCHkUz3z9vVMahma725xe8zXoT1ru7ymwAgz",
    "cupsey": "6DQAGJT7VZPVBsuG4kn3AvpyHCEi7B2RFFvMZdbqQqqP",
    "mrdevvvv0": "D9gQ6RhKEpnobPBUdWY5bPQt2p3zGk3iVz6ChpUi2ArA",
}

def associated_account(authority, asset):
    address = pda(ATA, authority, TOKEN, asset)
    send(ATA, [owner(alice.pubkey()), w(address), r(authority), r(asset), r(SYSTEM), r(TOKEN)], b'\x01', alice)
    return address

opening_cash = value(alice_cash)
components = []
per_trader = 200_000
for target in pump_five.values():
    pubkey = Pubkey.from_string(target)
    state = pda(TRADER, b'trader-vault', MANAGER, pubkey)
    share = pda(TRADER, b'trader-share', state)
    cash = associated_account(state, USDC)
    send(TRADER, [owner(alice.pubkey()), r(MANAGER), w(state), w(share), r(USDC), w(cash),
                  r(SYSTEM), r(TOKEN), r(config)], b'\x00' + bytes(pubkey), alice)
    held = associated_account(alice.pubkey(), share)
    accounts = [owner(alice.pubkey()), w(state), w(share), w(held), r(TOKEN), w(cash), w(alice_cash), r(TOKEN22)]
    send(TRADER, accounts, b'\x01' + u(per_trader, per_trader), alice)
    assert value(held) == per_trader and value(cash) == per_trader
    components.append((share, state, held, accounts))

components.sort(key=lambda leg: bytes(leg[0]))
limits = [per_trader] * len(components)
digest = sha256(b''.join(bytes(share) + u(per_trader) for share, *_ in components)).digest()
state = pda(PROGRAM, b'basket', digest)
mint = pda(PROGRAM, b'basket-share', state)
send(PROGRAM, [owner(alice.pubkey()), w(state), w(mint), r(SYSTEM), r(TOKEN)] + [r(leg[1]) for leg in components],
     bytes([0, len(components)]) + u(*limits), alice)
held_basket = associated_account(alice.pubkey(), mint)
exchange = [owner(alice.pubkey()), r(state), w(mint), w(held_basket), r(TOKEN)]
custodies = []
for share, _, held, _ in components:
    custody = associated_account(state, share)
    custodies.append(custody)
    exchange.extend([w(custody), w(held)])

assert value(alice_cash) == opening_cash - 1_000_000
send(PROGRAM, exchange, b'\x01' + u(1_000_000, *limits), alice)
assert value(held_basket) == value(mint, 36) == 1_000_000
assert all(value(custody) == per_trader for custody in custodies)
assert all(value(leg[2]) == 0 for leg in components)
send(PROGRAM, exchange, b'\x02' + u(1_000_000, *limits), alice)
assert value(held_basket) == value(mint, 36) == 0
assert all(value(custody) == 0 for custody in custodies)
for share, _, held, accounts in components:
    assert value(held) == per_trader
    send(TRADER, accounts, b'\x02' + u(per_trader, per_trader), alice)
    assert value(held) == value(share, 36) == 0
assert value(alice_cash) == opening_cash
print(f'Pump Five: received 1 basket ({mint}), verified five 0.2-share reserves and redeemed back to 1 fixture USDC.')

# Reprice the actual shares in an isolated bank. Only the post-trade cash
# balances are fixtures. Buying, minting, burning and redeeming use the ELFs.
unit = 1_000_000
for scenario, closing_dollars in (
    ('target wallets receive outside deposits', [20, 20, 20, 20, 20]),
    ('backing grows fivefold', [100, 100, 100, 100, 100]),
    ('backing falls 40 percent', [4, 20, 12, 18, 6]),
    ('new buyer after the rise', [100, 100, 100, 100, 100]),
):
    starting_cash = value(alice_cash)
    for _, _, _, accounts in components:
        send(TRADER, accounts, b'\x01' + u(20 * unit, 20 * unit), alice)
    lot_limits = [20 * unit] * 5
    send(PROGRAM, exchange, b'\x01' + u(100 * unit, *lot_limits), alice)
    assert starting_cash - value(alice_cash) == 100 * unit
    assert value(held_basket) == 100 * unit
    if scenario == 'target wallets receive outside deposits':
        for target in pump_five.values():
            target_key = Pubkey.from_string(target)
            outside = associated_account(target_key, USDC)
            send(TOKEN, [w(alice_cash), w(outside), owner(alice.pubkey())],
                 b'\x03' + u(80 * unit), alice)
            assert value(outside) == 80 * unit
    for (_, vault, _, accounts), dollars in zip(components, closing_dollars):
        custody = accounts[5].pubkey
        assert value(custody) == 20 * unit
        if dollars != 20:
            token_account(USDC, vault, dollars * unit, key=custody)
    # An additional buyer joining after a fivefold gain pays today's price.
    expected = sum(closing_dollars) * unit
    if scenario == 'new buyer after the rise':
        # The subsequent mint pays a 1% premium into the underlying vaults.
        new_shares = 3_960_396
        bob_cash = associated_account(bob.pubkey(), USDC)
        bob_basket = associated_account(bob.pubkey(), mint)
        send(TOKEN, [w(alice_cash), w(bob_cash), owner(alice.pubkey())],
             b'\x03' + u(100 * unit), alice)
        second_exchange = [owner(bob.pubkey()), r(state), w(mint), w(bob_basket), r(TOKEN)]
        second_components = []
        for custody, (share, _, _, accounts) in zip(custodies, components):
            bob_share = associated_account(bob.pubkey(), share)
            trader_accounts = list(accounts)
            trader_accounts[0] = owner(bob.pubkey())
            trader_accounts[3] = w(bob_share)
            trader_accounts[6] = w(bob_cash)
            send(TRADER, trader_accounts, b'\x01' + u(new_shares, 20 * unit), bob)
            second_components.append(trader_accounts)
            second_exchange.extend([w(custody), w(bob_share)])
        new_limits = [new_shares] * 5
        new_baskets = new_shares * 5
        send(PROGRAM, second_exchange, b'\x01' + u(new_baskets, *new_limits), bob)
        assert value(bob_cash) == 0 and value(bob_basket) == new_baskets
        assert value(held_basket) == 100 * unit
        send(PROGRAM, second_exchange, b'\x02' + u(new_baskets, *new_limits), bob)
        per_leg_proceeds = 120 * unit * new_shares // (20 * unit + new_shares)
        for accounts in second_components:
            send(TRADER, accounts, b'\x02' + u(new_shares, per_leg_proceeds), bob)
        late_proceeds = value(bob_cash)
        assert late_proceeds == 5 * per_leg_proceeds < 100 * unit
        expected += 100 * unit - late_proceeds
        print(f'Pump Five: a $100 lot bought after the rise redeemed for {late_proceeds / unit:.6f} USDC.')
    before = value(alice_cash)
    send(PROGRAM, exchange, b'\x02' + u(100 * unit, *lot_limits), alice)
    for (share, _, held, accounts), dollars in zip(components, closing_dollars):
        send(TRADER, accounts, b'\x02' + u(20 * unit, dollars * unit), alice)
        assert value(share, 36) == value(held) == value(accounts[5].pubkey) == 0
    proceeds = value(alice_cash) - before
    assert proceeds == expected
    assert value(held_basket) == value(mint, 36) == 0
    print(f'Pump Five: {scenario}; original lot cost 100 fixture USDC, redeemed {proceeds / unit:.6f} USDC.')


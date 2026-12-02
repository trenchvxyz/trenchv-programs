import json,base64,urllib.request,struct,sys,time,hashlib
from solders.pubkey import Pubkey
from solders.instruction import Instruction,AccountMeta
from solders.message import Message
from solders.transaction import Transaction
from solders.hash import Hash
idl=json.load(open(sys.argv[1]));P=Pubkey.from_string(idl['metadata']['address'])
const={c['name']:c['value'] for c in idl['constants']}
VAULT=Pubkey.from_string(const['TRADER_VAULT_PROGRAM']);MGR=Pubkey.from_string(const['MANAGER'])
TOKEN=Pubkey.from_string('TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA');ATA=Pubkey.from_string('ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL')
SYS=Pubkey.from_string('11111111111111111111111111111111')
def rpc(m,p):
    for n in range(8):
        try:
            r=urllib.request.Request('https://api.mainnet-beta.solana.com',json.dumps({'jsonrpc':'2.0','id':1,'method':m,'params':p}).encode(),{'content-type':'application/json'})
            return json.load(urllib.request.urlopen(r))['result']
        except Exception:
            if n==7:raise
            time.sleep(6+6*n)
ok=True
def check(label,cond,extra=''):
    global ok;ok&=bool(cond);print('PASS' if cond else 'FAIL',label,extra)
get=lambda k:base64.b64decode(rpc('getAccountInfo',[str(k),{'encoding':'base64'}])['value']['data'][0])
pd=Pubkey.find_program_address([bytes(P)],Pubkey.from_string('BPFLoaderUpgradeab1e11111111111111111111111'))[0]
raw=get(pd);n=idl['metadata']['binaryBytes']
check('on-chain binary sha256',hashlib.sha256(raw[45:45+n]).hexdigest()==idl['metadata']['binarySha256'] and not any(raw[45+n:]),'deployed slot %d'%struct.unpack_from('<Q',raw,4)[0])
check('upgrade authority = manager',str(Pubkey.from_bytes(raw[13:45]))==str(MGR))
# opcodes, fixed account counts and fixed data lengths from the REQUIRE checks in src/basket.c
src={0:(5,2),1:(5,9),2:(5,9),3:(7,1)}
for i in idl['instructions']:
    fixed=1+sum({'u8':1,'u64':8}[a['type']] for a in i['args'] if isinstance(a['type'],str))
    check('ix %d %-16s'%(i['discriminant']['value'],i['name']),src[i['discriminant']['value']]==(len(i['accounts']),fixed))
def dec(d):
    f={'tag':bytes(d[:8]),'legCount':d[8],'recipeDigest':bytes(d[9:41]),'basketMint':str(Pubkey.from_bytes(d[41:73])),'legs':[]}
    assert len(d)==73+72*f['legCount']
    for i in range(f['legCount']):
        o=73+72*i;f['legs'].append({'shareMint':Pubkey.from_bytes(d[o:o+32]),'quantity':struct.unpack_from('<Q',d,o+32)[0],'custody':Pubkey.from_bytes(d[o+40:o+72])})
    return f
accts=[a for a in rpc('getProgramAccounts',[str(P),{'encoding':'base64'}])]
print('   baskets on mainnet:',len(accts))
first=None
for a in accts:
    key=Pubkey.from_string(a['pubkey']);B=dec(base64.b64decode(a['account']['data'][0]))
    recipe=b''.join(bytes(l['shareMint'])+struct.pack('<Q',l['quantity']) for l in B['legs'])
    good=B['tag']==b'TVBASK01' and hashlib.sha256(recipe).digest()==B['recipeDigest']
    good&=Pubkey.find_program_address([b'basket',B['recipeDigest']],P)[0]==key
    good&=str(Pubkey.find_program_address([b'basket-share',bytes(key)],P)[0])==B['basketMint']
    good&=all(bytes(x['shareMint'])<bytes(y['shareMint']) for x,y in zip(B['legs'],B['legs'][1:]))
    good&=all(Pubkey.find_program_address([bytes(key),bytes(TOKEN),bytes(l['shareMint'])],ATA)[0]==l['custody'] for l in B['legs'])
    mint=get(B['basketMint']);supply=struct.unpack_from('<Q',mint,36)[0]
    good&=mint[44]==6 and Pubkey.from_bytes(mint[4:36])==key and mint[46]==0
    vaults=[]
    for l in B['legs']:
        m=get(l['shareMint']);v=Pubkey.from_bytes(m[4:36]);vaults.append(v)   # share mint authority is its trader vault
    check('basket %s'%str(key)[:8],good,'legs %d supply %d quantities %s'%(B['legCount'],supply,[l['quantity'] for l in B['legs']]))
    if not first:first=(key,B,vaults)
def sim(label,op,metas,data,expect,payer):
    tx=Transaction.new_unsigned(Message.new_with_blockhash([Instruction(P,bytes([op])+data,metas)],payer,Hash.default()))
    r=rpc('simulateTransaction',[base64.b64encode(bytes(tx)).decode(),{'encoding':'base64','sigVerify':False,'replaceRecentBlockhash':True}])['value']
    err=r['err'];code=err['InstructionError'][1].get('Custom') if isinstance(err,dict) and isinstance(err['InstructionError'][1],dict) else err
    check('simulate '+label,code==expect,'-> %s (units %s)'%(code,r.get('unitsConsumed')))
R=lambda k:AccountMeta(k,False,False);W=lambda k:AccountMeta(k,False,True)
if first:
    key,B,vaults=first;bm=Pubkey.from_string(B['basketMint']);n=B['legCount']
    init=[AccountMeta(MGR,True,True),W(key),W(bm),R(SYS),R(TOKEN)]+[R(v) for v in vaults]
    q=b''.join(struct.pack('<Q',l['quantity']) for l in B['legs'])
    sim('initializeBasket for a recipe that already exists -> BadAccount',0,init,bytes([n])+q,2,MGR)
    sim('initializeBasket with one quantity changed -> different PDA, BadAccount',0,init,bytes([n])+struct.pack('<Q',B['legs'][0]['quantity']+1)+q[8:],2,MGR)
    sim('initializeBasket with legs out of mint order -> BadAccount',0,init[:5]+[R(vaults[1]),R(vaults[0])]+[R(v) for v in vaults[2:]],bytes([n])+q,2,MGR)
    short=[AccountMeta(MGR,True,False),R(key),W(bm),W(B['legs'][0]['custody']),R(TOKEN)]+[W(l['custody']) for l in B['legs'][:2] for _ in (0,1)]
    sim('redeem with too few accounts -> BadInstruction',2,short,struct.pack('<Q',1)+b'\0'*8*n,1,MGR)
    sim('redeem against an account that is not a basket -> BadState',2,[short[0],R(vaults[0])]+short[2:],struct.pack('<Q',1)+b'\0'*8*n,4,MGR)
if first:
    MPX=Pubkey.from_string('metaqbxxUerdq28cj1RbAWkYQm3ybzjb6a8bt518x1s');md=Pubkey.find_program_address([b'metadata',bytes(MPX),bytes(bm)],MPX)[0]
    pm=[AccountMeta(MGR,True,True),R(key),R(bm),W(md),R(MGR),R(SYS),R(MPX)]
    exists=rpc('getAccountInfo',[str(md),{'encoding':'base64'}])['value'] is not None
    sim('publishMetadata for the live basket mint (metadata %s)'%('exists, no-op' if exists else 'not yet created'),3,pm,str(bm).encode(),None,MGR)
    sim('publishMetadata with another mint address as text -> BadAccount',3,pm,str(key).encode(),2,MGR)
sim('unknown opcode -> BadInstruction',9,[AccountMeta(MGR,True,False)],b'',1,MGR)
print('\nALL PASS' if ok else '\nFAILURES','at slot',rpc('getSlot',[]))

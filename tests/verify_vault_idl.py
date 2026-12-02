import json,base64,urllib.request,struct,sys,time
from solders.pubkey import Pubkey
from solders.instruction import Instruction,AccountMeta
from solders.message import Message
from solders.transaction import Transaction
from solders.hash import Hash
idl=json.load(open(sys.argv[1]));P=Pubkey.from_string(idl['metadata']['address']);MGR=Pubkey.from_string(idl['metadata']['manager'])
TOKEN=Pubkey.from_string('TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA');T22=Pubkey.from_string('TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb')
USDC=Pubkey.from_string(next(c for c in idl['constants'] if c['name']=='USDC_MINT')['value'])
def rpc(m,p):
    for n in range(8):
        try:
            r=urllib.request.Request('https://api.mainnet-beta.solana.com',json.dumps({'jsonrpc':'2.0','id':1,'method':m,'params':p}).encode(),{'content-type':'application/json'})
            return json.load(urllib.request.urlopen(r))['result']
        except Exception as e:
            if n==7:raise
            time.sleep(6+6*n)
types={t['name']:t for t in idl['types']}
def size(t):
    if t=='u64':return 8
    if t=='u32':return 4
    if t=='u8':return 1
    if t=='publicKey':return 32
    if 'defined' in t:return sum(size(f['type']) for f in types[t['defined']]['type']['fields'])
    return size(t['array'][0])*t['array'][1]
def val(t,d,o):
    if t=='u64':return struct.unpack_from('<Q',d,o)[0]
    if t=='u32':return struct.unpack_from('<I',d,o)[0]
    if t=='u8':return d[o]
    if t=='publicKey':return str(Pubkey.from_bytes(d[o:o+32]))
    if 'defined' in t:
        out={}
        for f in types[t['defined']]['type']['fields']:out[f['name']]=val(f['type'],d,o);o+=size(f['type'])
        return out
    e,n=t['array']
    return bytes(d[o:o+n]) if e=='u8' else [val(e,d,o+i*size(e)) for i in range(n)]
def dec(name,d):
    out={};o=0
    for f in next(a for a in idl['accounts'] if a['name']==name)['type']['fields']:out[f['name']]=val(f['type'],d,o);o+=size(f['type'])
    assert o==len(d),(name,o,len(d));return out
ok=True
def check(label,cond,extra=''):
    global ok;ok&=bool(cond);print('PASS' if cond else 'FAIL',label,extra)
for n,l in {'Vault':672,'Config':72}.items():
    check('size '+n,sum(size(f['type']) for f in next(a for a in idl['accounts'] if a['name']==n)['type']['fields'])==l)
# fixed account count and fixed data length taken from the REQUIRE checks in src/trader_vault.c
src={0:(9,33),1:(5,9),2:(5,9),3:(11,42),4:(11,42),5:(3,2),6:(8,25),7:(8,25),8:(12,42),9:(12,42),10:(12,42),11:(12,42),12:(3,33),13:(2,33)}
for i in idl['instructions']:
    op=i['discriminant']['value'];n=1+sum(size(a['type']) for a in i['args'] if not(isinstance(a['type'],dict) and 'vec' in a['type']))
    check('ix %2d %-17s'%(op,i['name']),src.get(op)==(len(i['accounts']),n),'fixed accounts %d fixed data %d'%(len(i['accounts']),n))
check('all opcodes covered',set(src)=={i['discriminant']['value'] for i in idl['instructions']})
# on-chain program bytes
pd=Pubkey.find_program_address([bytes(P)],Pubkey.from_string('BPFLoaderUpgradeab1e11111111111111111111111'))[0]
raw=base64.b64decode(rpc('getAccountInfo',[str(pd),{'encoding':'base64'}])['value']['data'][0])
import hashlib
check('on-chain binary sha256',hashlib.sha256(raw[45:45+idl['metadata']['binaryBytes']]).hexdigest()==idl['metadata']['binarySha256'])
check('upgrade authority = manager',str(Pubkey.from_bytes(raw[13:45]))==str(MGR))
pda=lambda *s:Pubkey.find_program_address(list(s),P)[0]
get=lambda k:(lambda v:None if v is None else (base64.b64decode(v['data'][0]),v['owner']))(rpc('getAccountInfo',[str(k),{'encoding':'base64'}])['value'])
cfg=pda(b'mirror-config',bytes(MGR));C=dec('Config',get(cfg)[0])
check('config',C['tag']==b'TVCONFIG' and C['manager']==str(MGR),'mirrorSigner '+C['mirrorSigner'])
accts=rpc('getProgramAccounts',[str(P),{'encoding':'base64','filters':[{'dataSize':672}]}])
print('   vaults on mainnet:',len(accts))
live=None
for a in accts:
    d=base64.b64decode(a['account']['data'][0]);V=dec('Vault',d);key=a['pubkey']
    good=V['tag']==b'TVSHARE1' and str(pda(b'trader-vault',bytes(Pubkey.from_string(V['manager'])),bytes(Pubkey.from_string(V['trader']))))==key
    good&=str(pda(b'trader-share',bytes(Pubkey.from_string(key))))==V['shareMint'] and V['assets'][0]['mint']==str(USDC) and 1<=V['assetCount']<=8
    mint=get(V['shareMint'])[0];supply=struct.unpack_from('<Q',mint,36)[0]
    good&=mint[44]==6 and str(Pubkey.from_bytes(mint[4:36]))==key and mint[46]==0
    bal=[]
    for s in V['assets'][:V['assetCount']]:
        t=get(s['custody'])[0];good&=str(Pubkey.from_bytes(t[:32]))==s['mint'] and str(Pubkey.from_bytes(t[32:64]))==key;bal.append(struct.unpack_from('<Q',t,64)[0])
    check('vault '+key[:8]+' trader '+V['trader'][:8],good,'assets %d supply %d balances %s seedSlot %d seq %d lock %d'%(V['assetCount'],supply,bal,V['seedSlot'],V['sequence'],V['lock']))
    if supply and V['assetCount']==1 and V['manager']==str(MGR) and not live:live=(key,V,supply,bal)
def sim(label,name,keys,metas_extra,data,expect,payer):
    i=next(x for x in idl['instructions'] if x['name']==name)
    metas=[AccountMeta(k,a['isSigner'],a['isMut']) for a,k in zip(i['accounts'],keys)]+metas_extra
    tx=Transaction.new_unsigned(Message.new_with_blockhash([Instruction(P,bytes([i['discriminant']['value']])+data,metas)],payer,Hash.default()))
    r=rpc('simulateTransaction',[base64.b64encode(bytes(tx)).decode(),{'encoding':'base64','sigVerify':False,'replaceRecentBlockhash':True}])['value']
    err=r['err'];code=err['InstructionError'][1].get('Custom') if isinstance(err,dict) and isinstance(err['InstructionError'][1],dict) else err
    check('simulate '+label,code==expect,'-> %s (units %s)'%(code,r.get('unitsConsumed')))
    return r
if live:
    key,V,supply,bal=live;vk=Pubkey.from_string(key);sm=Pubkey.from_string(V['shareMint']);cust=Pubkey.from_string(V['assets'][0]['custody'])
    # find a current share holder and that wallet's USDC account
    sigs=rpc('getSignaturesForAddress',[str(sm),{'limit':20}]);hs=None;held=0
    for g in reversed(sigs):
        if g['err']:continue
        tx=rpc('getTransaction',[g['signature'],{'encoding':'jsonParsed','maxSupportedTransactionVersion':0}])
        for b in tx['meta']['postTokenBalances']:
            if b['mint']==str(sm) and int(b['uiTokenAmount']['amount']):
                cand=Pubkey.from_string(tx['transaction']['message']['accountKeys'][b['accountIndex']]['pubkey']);now=get(cand)
                if now and struct.unpack_from('<Q',now[0],64)[0]:hs=cand;held=struct.unpack_from('<Q',now[0],64)[0]
        if hs:break
    holder=Pubkey.from_bytes(get(hs)[0][32:64])
    ua=rpc('getTokenAccountsByOwner',[str(holder),{'mint':str(USDC)},{'encoding':'base64'}])['value']
    if ua and held:
        hu=Pubkey.from_string(ua[0]['pubkey']);n=min(held,1000)
        rem=[AccountMeta(cust,False,True),AccountMeta(hu,False,True),AccountMeta(T22,False,False)]
        want=bal[0]*n//supply
        sim('redeem %d shares, min %d USDC units'%(n,want),'redeem',[holder,vk,sm,hs,TOKEN],rem,struct.pack('<QQ',n,want),None,holder)
        sim('redeem asking one unit more than pro-rata -> BadQuote','redeem',[holder,vk,sm,hs,TOKEN],rem,struct.pack('<QQ',n,want+1),5,holder)
        sim('redeem more than supply -> BadAmount','redeem',[holder,vk,sm,hs,TOKEN],rem,struct.pack('<QQ',supply+1,0),7,holder)
        sim('redeem with a wrong account count -> BadInstruction','redeem',[holder,vk,sm,hs,TOKEN],rem[:2],struct.pack('<QQ',n,want),1,holder)
    else:print('   no holder with a USDC account found; redeem simulation skipped')
    print('   holder is manager:',str(holder)==str(MGR));X=Pubkey.from_string(C['mirrorSigner']);sim('setMirrorSigner from a non-manager -> BadSigner','setMirrorSigner',[X,vk],[],bytes(X),3,X)
    sim('delistAsset index 0 -> BadInstruction','delistAsset',[holder,vk,cust],[],bytes([0]),1,holder)
else:print('   no funded single-asset vault; simulations skipped')
sim('configure again for the manager -> already exists','configure',[MGR,cfg,Pubkey.from_string('11111111111111111111111111111111')],[],bytes(MGR),2,MGR)
print('\nALL PASS' if ok else '\nFAILURES','at slot',rpc('getSlot',[]))

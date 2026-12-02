import json,base64,urllib.request,struct,sys
from solders.pubkey import Pubkey
from solders.instruction import Instruction,AccountMeta
from solders.message import Message
from solders.transaction import Transaction
from solders.hash import Hash
idl=json.load(open(sys.argv[1]));P=Pubkey.from_string(idl['metadata']['address']);O=Pubkey.from_string(idl['metadata']['reserveOrigin'])
SYS=Pubkey.from_string('11111111111111111111111111111111')
def rpc(m,p):
    r=urllib.request.Request('https://api.mainnet-beta.solana.com',json.dumps({'jsonrpc':'2.0','id':1,'method':m,'params':p}).encode(),{'content-type':'application/json'})
    return json.load(urllib.request.urlopen(r))['result']
def size(t):
    if t in('u64','i64'):return 8
    if t=='u8':return 1
    if t=='publicKey':return 32
    return size(t['array'][0])*t['array'][1]
def dec(name,d):
    out={};o=0
    for f in next(a for a in idl['accounts'] if a['name']==name)['type']['fields']:
        t=f['type'];n=size(t)
        out[f['name']]=struct.unpack_from('<Q',d,o)[0] if t=='u64' else struct.unpack_from('<q',d,o)[0] if t=='i64' else d[o] if t=='u8' else str(Pubkey.from_bytes(d[o:o+32])) if t=='publicKey' else bytes(d[o:o+n])
        o+=n
    assert o==len(d),(name,o,len(d));return out
def enc(name,**kw):
    i=next(x for x in idl['instructions'] if x['name']==name);b=bytes([i['discriminant']['value']])
    for a in i['args']:
        v=kw[a['name']];b+=bytes([v]) if a['type']=='u8' else struct.pack('<Q',v) if a['type']=='u64' else bytes(Pubkey.from_string(v))
    return i,b
ok=True
def check(label,cond,extra=''):
    global ok;ok&=bool(cond);print('PASS' if cond else 'FAIL',label,extra)
# 1. struct sizes vs source constants
for n,l in {'Reserve':184,'Market':192,'Position':144,'Observation':112,'Lot':120}.items():
    check('size '+n,sum(size(f['type']) for f in next(a for a in idl['accounts'] if a['name']==n)['type']['fields'])==l)
# 2. account count and data length vs the program's own REQUIRE checks (read from source)
src={0:(4,33),1:(4,17),2:(6,42),20:(6,42),21:(6,42),22:(6,42),23:(6,42),3:(6,9),4:(6,1),5:(4,1),6:(2,9),7:(2,41),8:(3,1),9:(3,41),10:(4,1),11:(4,25),12:(3,25),13:(3,9),14:(4,1),19:(4,1),15:(4,25),16:(3,25),18:(6,25)}
for i in idl['instructions']:
    op=i['discriminant']['value'];n=1+sum(size(a['type']) for a in i['args'])
    check('ix %2d %-22s'%(op,i['name']),src.get(op)==(len(i['accounts']),n),'accounts %d data %d'%(len(i['accounts']),n))
check('all opcodes covered',set(src)=={i['discriminant']['value'] for i in idl['instructions']})
# 3. decode live mainnet accounts through the IDL
get=lambda k:base64.b64decode(rpc('getAccountInfo',[str(k),{'encoding':'base64'}])['value']['data'][0])
pda=lambda *s:Pubkey.find_program_address(list(s),P)[0]
reserve=pda(b'reserve',bytes(O));R=dec('Reserve',get(reserve))
check('reserve address',str(reserve)==idl['metadata']['reserve']);check('reserve tag',R['tag']==b'PVOVLT04',R['tag'])
check('reserve origin/admin',R['origin']==str(O)==R['admin']);print('   reserve',{k:v for k,v in R.items() if k not in('tag',)})
T=Pubkey.from_string('2S8i21U1QFhTcWeRJNMXib6Spejg7bj3G71j5TANbzuv');market=pda(b'market',bytes(O),bytes(T));M=dec('Market',get(market))
check('market links',M['tag']==b'PVOPEN01' and M['traderWallet']==str(T) and M['reserve']==str(reserve) and M['reserved']==bytes(40));print('   market',{k:v for k,v in M.items() if k not in('tag','reserved')})
check('market epoch = slot/128',M['markEpoch']==M['markSlot']//128)
lot=pda(b'lp-lot',bytes(reserve),bytes(O),struct.pack('<Q',0));L=dec('Lot',get(lot))
check('lot receipt',L['tag']==b'PVOLP002' and L['reserve']==str(reserve) and L['wallet']==str(O) and L['basisLamports']==R['principalLamports'],L['basisLamports'])
# 4. simulate IDL-built instructions on mainnet (nothing is signed or sent)
def sim(label,name,keys,expect,**kw):
    i,data=enc(name,**kw)
    metas=[AccountMeta(k,a['isSigner'],a['isMut']) for a,k in zip(i['accounts'],keys)]
    tx=Transaction.new_unsigned(Message.new_with_blockhash([Instruction(P,data,metas)],O,Hash.default()))
    r=rpc('simulateTransaction',[base64.b64encode(bytes(tx)).decode(),{'encoding':'base64','sigVerify':False,'replaceRecentBlockhash':True}])['value']
    err=r['err'];code=err['InstructionError'][1].get('Custom') if isinstance(err,dict) and isinstance(err['InstructionError'][1],dict) else err
    check('simulate '+label,code==expect,'-> %s (units %s)'%(code,r.get('unitsConsumed')))
C=Pubkey.from_string('6DQAGJT7VZPVBsuG4kn3AvpyHCEi7B2RFFvMZdbqQqqP')
sim('initializeMarket for an uninitialized trader','initializeMarket',[O,pda(b'market',bytes(O),bytes(C)),reserve,SYS],None,traderWallet=str(C))
sim('depositFixed 0.001 SOL at reserve.lotNonce','depositFixed',[O,reserve,pda(b'lp-lot',bytes(reserve),bytes(O),struct.pack('<Q',R['lotNonce'])),SYS],None,nonce=R['lotNonce'],amountLamports=1000000,minimumLamports=1000000)
sim('depositFixed with a stale nonce -> BadAmount','depositFixed',[O,reserve,pda(b'lp-lot',bytes(reserve),bytes(O),struct.pack('<Q',R['lotNonce']+5)),SYS],7,nonce=R['lotNonce']+5,amountLamports=1000000,minimumLamports=1000000)
slot=rpc('getSlot',[]);ep=slot//128+1
okeys=lambda:[O,market,pda(b'position',bytes(market),bytes(O),struct.pack('<Q',M['nextNonce'])),pda(b'observation',bytes(market),struct.pack('<Q',ep)),SYS,reserve]
sim('open 1x long on a market whose mark is stale -> BadTime','open',okeys(),6,side=1,nonce=M['nextNonce'],amountLamports=10000000,targetEpoch=ep,minEntryPrice=1,maxEntryPrice=10**10)
sim('openDouble with the 1x side code -> BadState','openDouble',okeys(),4,side=1,nonce=M['nextNonce'],amountLamports=10000000,targetEpoch=ep,minEntryPrice=1,maxEntryPrice=10**10)
sim('openDouble with trader-funded side code 5 -> BadTime','openDouble',okeys(),6,side=5,nonce=M['nextNonce'],amountLamports=10000000,targetEpoch=ep,minEntryPrice=1,maxEntryPrice=10**10)
sim('legacy op 2 on the live reserve -> BadState','openMatchedLegacy',okeys(),4,side=1,nonce=M['nextNonce'],amountLamports=10000000,targetEpoch=ep,minEntryPrice=1,maxEntryPrice=10**10)
sim('adminWithdraw on the live reserve -> BadState','adminWithdraw',[O,reserve],4,amountLamports=1)
sim('depositLp on the live reserve -> BadState','depositLp',[O,reserve,pda(b'lp-lot',bytes(reserve),bytes(O),struct.pack('<Q',R['lotNonce'])),SYS],4,nonce=R['lotNonce'],amountLamports=1000000,minimumShares=1)
print('\nALL PASS' if ok else '\nFAILURES','at slot',slot)

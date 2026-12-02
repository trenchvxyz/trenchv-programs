#include "sbf_common.h"

// Each manager namespace has one immutable share mint and one custody ledger per trader.
enum { MANAGER=8, TARGET=40, SHARE_MINT=72, ASSET_COUNT=104, SEQUENCE=112,
       LOCK=105, SEED_SLOT=106, MIRROR_SIGNER=120, ASSETS=152, MAX_ASSETS=8, RECEIPT=ASSETS+64*MAX_ASSETS, STATE_LEN=RECEIPT+8 };
static const uint8_t TAG[]="TVSHARE1", PREFIX[]="trader-vault";
static const uint8_t CONFIG[]="TVCONFIG", SETTINGS[]="mirror-config", MINT_SEED[]="trader-share";
static const SolPubkey TOKEN={{6,221,246,225,215,101,161,147,217,203,225,70,206,235,121,172,28,180,133,237,95,91,55,145,58,140,245,133,126,255,0,169}};
static const SolPubkey TOKEN22={{6,221,246,225,238,117,143,222,24,66,93,188,228,108,205,218,182,26,252,77,131,185,13,39,254,189,249,40,216,161,139,252}};
static const uint8_t IX_SYSVAR[32]={6,167,213,23,24,123,209,102,53,218,212,4,85,253,194,192,193,36,198,143,33,86,117,165,219,186,203,95,8,0,0,0};
static const uint8_t USDC[32]={198,250,122,243,190,219,173,58,61,101,243,106,171,201,116,49,177,187,228,194,210,246,224,228,124,166,2,3,69,47,93,97};
#ifdef TRENCHV_SHARE_METADATA_V1
#include "../metadata-v1/share_metadata.h"
#endif

static bool spl(const SolAccountInfo *a,uint64_t len) {
    return !a->executable && key_matches(a->owner,TOKEN.x) && a->data_len==len;
}
static bool supported_token(const SolAccountInfo *a,bool mint) {
    unsigned base=mint?82:165;
    if(spl(a,base)) return true;
    if(!key_matches(a->owner,TOKEN22.x) || a->executable) return false;
    if(a->data_len==base) return true;
    if(a->data_len<166 || a->data[165]!=(mint?1:2)) return false;
    for(uint64_t i=166;i<a->data_len;) {
        if(a->data_len-i<4) return false;
        unsigned type=a->data[i]|(a->data[i+1]<<8), len=a->data[i+2]|(a->data[i+3]<<8);
        if((mint?(type!=18 && type!=19):(type!=7 || len!=0)) || a->data_len-i-4<len) return false;
        i+=4+len;
    }
    return true;
}
static bool account_for(const SolAccountInfo *a,const SolPubkey *owner,const uint8_t *mint) {
    return supported_token(a,false) && a->is_writable && a->data[108]==1 &&
           key_matches(owner,a->data+32) && sol_memcmp(a->data,mint,32)==0;
}
static bool clean_custody(const SolAccountInfo *a,const SolPubkey *vault,const uint8_t *mint) {
    return account_for(a,vault,mint) && a->data[72]==0 && a->data[129]==0 && a->data[109]==0;
}
static uint64_t amount(const SolAccountInfo *a) { return read_u64(a->data+64); }
static uint8_t *entry(const SolAccountInfo *state,unsigned i) {return state->data+ASSETS+64*i;}
static bool listed(const SolAccountInfo *asset,const SolAccountInfo *state,unsigned i) {
    const uint8_t *record=entry(state,i);
    return key_matches(asset->key,record+32) && clean_custody(asset,state->key,record);
}
static uint64_t token_op(uint8_t op,uint64_t n,const SolAccountInfo *first,const SolAccountInfo *second,
                         const SolAccountInfo *authority,const SolSignerSeeds *signer) {
    if (!n) return SUCCESS;
    uint8_t bytes[9]={op};write_u64(bytes+1,n);
    SolAccountMeta metas[]={{first->key,true,false},{second->key,true,false},{authority->key,false,true}};
    SolAccountInfo infos[]={*first,*second,*authority};
    SolInstruction ix={first->owner,metas,3,bytes,9};
    return sol_invoke_signed(&ix,infos,3,signer,signer?1:0);
}
// Exact floor or ceiling of balance * shares / supply. Explicit division avoids a host runtime helper.
static uint64_t proportional(uint64_t balance,uint64_t shares,uint64_t supply,bool ceil,uint64_t *out) {
    REQUIRE(supply,BAD_AMOUNT);
    uint64_t lo=(uint32_t)balance,hi=balance>>32,sl=(uint32_t)shares,sh=shares>>32;
    uint64_t p0=lo*sl,p1=hi*sl+(p0>>32),p2=lo*sh+(uint32_t)p1;
    uint64_t rem=hi*sh+(p1>>32)+(p2>>32),bits=(p2<<32)|(uint32_t)p0,quotient=0;
    REQUIRE(rem<supply,BAD_AMOUNT);
    for (unsigned i=0;i<64;i++) {
        bool carry=rem>>63;
        rem=(rem<<1)|(bits>>63);bits<<=1;quotient<<=1;
        if(carry || rem>=supply){rem-=supply;quotient++;}
    }
    REQUIRE(!ceil || !rem || quotient!=UINT64_MAX,BAD_AMOUNT);
    *out=quotient+(ceil && rem);return SUCCESS;
}
static uint64_t initialize(const SolParameters *p) {
    REQUIRE(p->ka_num==9 && p->data_len==33,BAD_INSTRUCTION);
    SolAccountInfo *a=p->ka;
    REQUIRE(wallet_signer(a) && system_program(a+6) && key_matches(a[7].key,TOKEN.x) && a[7].executable,BAD_SIGNER);
    REQUIRE(program_account(a+8,p->program_id,72,CONFIG) && key_matches(a[1].key,a[8].data+8),BAD_ACCOUNT);
    const uint8_t *trader=p->data+1;
    REQUIRE(sol_memcmp(trader,SYSTEM_ID.x,32)!=0,BAD_ACCOUNT);
    uint8_t bump;SolSignerSeed seeds[]={{PREFIX,sizeof(PREFIX)-1},{a[1].key->x,32},{trader,32},{&bump,1}};
    CHECK(check_pda(a+2,p->program_id,seeds,3,&bump));
    uint8_t mint_bump;SolSignerSeed mint_seeds[]={{MINT_SEED,sizeof(MINT_SEED)-1},{a[2].key->x,32},{&mint_bump,1}};
    CHECK(check_pda(a+3,p->program_id,mint_seeds,2,&mint_bump));
    REQUIRE(key_matches(a[4].key,USDC) && spl(a+4,82) && a[4].data[44]==6 &&
            clean_custody(a+5,a[2].key,USDC),BAD_ACCOUNT);
    uint64_t rent;CHECK(minimum_balance(STATE_LEN,&rent));
    CHECK(initialize_pda(a,a+2,p->program_id,seeds,4,STATE_LEN,rent));
    CHECK(minimum_balance(82,&rent));CHECK(initialize_pda(a,a+3,&TOKEN,mint_seeds,3,82,rent));
    uint8_t data_mint[35]={20,6};sol_memcpy(data_mint+2,a[2].key->x,32);
    SolAccountMeta meta={a[3].key,true,false};
    SolInstruction ix={(SolPubkey*)&TOKEN,&meta,1,data_mint,sizeof(data_mint)};
    SolAccountInfo info=a[3];info.data_len=82;CHECK(sol_invoke(&ix,&info,1));
    uint8_t *data=a[2].data;
    sol_memcpy(data,TAG,8);sol_memcpy(data+MANAGER,a[1].key->x,32);
    sol_memcpy(data+TARGET,trader,32);sol_memcpy(data+SHARE_MINT,a[3].key->x,32);
    sol_memcpy(data+MIRROR_SIGNER,a[8].data+40,32);
    data[ASSET_COUNT]=1;sol_memcpy(entry(a+2,0),USDC,32);sol_memcpy(entry(a+2,0)+32,a[5].key->x,32);
    return SUCCESS;
}
#ifdef TRENCHV_BASKET_DIRECT_EXIT
#include "../basket-vault/direct-exit/trader-beneficiary.h"
#define SHARE_RECIPIENT recipient
#else
#define SHARE_RECIPIENT a[0].key
#endif
static uint64_t exchange_shares(const SolParameters *p,const SolSignerSeeds *signer,bool deposit) {
    SolAccountInfo *a=p->ka,*state=a+1;
    unsigned count=state->data[ASSET_COUNT];
#ifdef TRENCHV_BASKET_DIRECT_EXIT
    const SolPubkey *recipient=a[0].key;
    SolParameters normal;
    if(p->data[0]==17) {
        REQUIRE(!deposit && count>=1 && count<=MAX_ASSETS && p->ka_num==7+2*count,BAD_INSTRUCTION);
        const SolAccountInfo *beneficiary=a+p->ka_num-1;
        CHECK(verify_basket_share_source(a,a+2,a+3,beneficiary));
        recipient=beneficiary->key;
        normal=*p;
        normal.ka_num--;
        p=&normal;
    }
#endif
    REQUIRE(p->ka_num==6+2*count && p->data_len==9+8*count,BAD_INSTRUCTION);
    REQUIRE(key_matches(a[p->ka_num-1].key,TOKEN22.x) && a[p->ka_num-1].executable,BAD_ACCOUNT);
    REQUIRE(a[0].is_signer && spl(a+2,82) && a[2].is_writable && key_matches(a[2].key,state->data+SHARE_MINT) &&
            account_for(a+3,a[0].key,a[2].key->x) && a[4].executable && key_matches(a[4].key,TOKEN.x),BAD_ACCOUNT);
    uint64_t shares=read_u64(p->data+1),supply=read_u64(a[2].data+36);
    REQUIRE(shares && (deposit || shares<=supply),BAD_AMOUNT);
    if (!supply) {
        REQUIRE(deposit && count==1 && state->is_writable,BAD_STATE);
        Clock clock;CHECK(sol_get_clock_sysvar(&clock));
        REQUIRE(clock.slot<=UINT32_MAX,BAD_TIME);
        uint32_t seed_slot=(uint32_t)clock.slot;
        sol_memcpy(state->data+SEED_SLOT,&seed_slot,sizeof(seed_slot));
    }
    bool transferred=false;
    uint64_t minted=shares;
    for(unsigned i=0;i<count;i++) {
        SolAccountInfo *custody=a+5+2*i,*user=custody+1;
        REQUIRE(listed(custody,state,i) && account_for(user,SHARE_RECIPIENT,custody->data) &&
                !key_matches(user->key,custody->key->x),BAD_ACCOUNT);
        uint64_t units=shares,limit=read_u64(p->data+9+i*8);
        if(supply) {
            CHECK(proportional(amount(custody),shares,supply,deposit,&units));
            if(deposit) CHECK(proportional(units,10100,10000,true,&units));
        } else {
            // Unsolicited USDC predating the first seed is a gift to the first
            // holder. Include it in supply so dust cannot block initialization.
            REQUIRE(amount(custody)<=UINT64_MAX-shares,BAD_AMOUNT);
            minted=shares+amount(custody);
        }
        REQUIRE(deposit?units<=limit:units>=limit,BAD_QUOTE);
        CHECK(token_op(3,units,deposit?user:custody,deposit?custody:user,deposit?a:state,deposit?0:signer));
        transferred|=units!=0;
    }
    REQUIRE(transferred,BAD_AMOUNT);
    return deposit?token_op(7,minted,a+2,a+3,state,signer):token_op(8,shares,a+3,a+2,a,0);
}
#undef SHARE_RECIPIENT
// Cash dealing uses the live custody balances. The manager co-signs the exact
// holder transaction, including the per-asset micro-USDC quotes and their slots.
// Each quote is micro-USDC per one whole token in raw units (the denominator).
static uint64_t cash_deal(const SolParameters *p,const SolSignerSeeds *signer,bool buying) {
    SolAccountInfo *a=p->ka,*s=a+1;unsigned count=s->data[ASSET_COUNT];
    REQUIRE(p->ka_num==7+count && p->data_len==25+16*(count-1),BAD_INSTRUCTION);
    REQUIRE(a[0].is_signer && a[5].is_signer && key_matches(a[5].key,s->data+MIRROR_SIGNER),BAD_SIGNER);
    REQUIRE(spl(a+2,82) && a[2].is_writable && key_matches(a[2].key,s->data+SHARE_MINT) &&
            account_for(a+3,a[0].key,a[2].key->x) && a[4].executable && key_matches(a[4].key,TOKEN.x) &&
            account_for(a+6,a[0].key,USDC) && listed(a+7,s,0) && !key_matches(a[0].key,s->key->x),BAD_ACCOUNT);
    uint64_t supply=read_u64(a[2].data+36),cash=amount(a+7),nav=cash;
    uint64_t input=read_u64(p->data+1),minimum=read_u64(p->data+9),slot=read_u64(p->data+17);
    Clock clock;CHECK(sol_get_clock_sysvar(&clock));
    REQUIRE(supply && input && minimum && slot<=clock.slot && clock.slot-slot<=150,BAD_QUOTE);
    for(unsigned i=1;i<count;i++) {
        REQUIRE(listed(a+7+i,s,i),BAD_ACCOUNT);
        uint64_t price=read_u64(p->data+25+(i-1)*16),units=read_u64(p->data+33+(i-1)*16),value;
        REQUIRE(price && units,BAD_QUOTE);
        CHECK(proportional(amount(a+7+i),price,units,false,&value));
        REQUIRE(nav<=UINT64_MAX-value,BAD_AMOUNT);nav+=value;
    }
    uint64_t gross,output;
    if(buying) {
        CHECK(proportional(input,supply,nav,false,&gross));
        CHECK(proportional(gross,10000,10100,false,&output));
        REQUIRE(output>=minimum,BAD_QUOTE);
        CHECK(token_op(3,input,a+6,a+7,a,0));
        return token_op(7,output,a+2,a+3,s,signer);
    }
    // All-share exits use the pro-rata path so nothing is left ownerless.
    REQUIRE(input<supply,BAD_AMOUNT);
    CHECK(proportional(input,nav,supply,false,&gross));
    CHECK(proportional(gross,9970,10000,false,&output));
    REQUIRE(output<=cash && output>=minimum,BAD_QUOTE);
    CHECK(token_op(8,input,a+3,a+2,a,0));
    return token_op(3,output,a+7,a+6,s,signer);
}
static unsigned u16(const uint8_t *bytes) {return bytes[0]|(bytes[1]<<8);}
#ifdef TRENCHV_GUARDED_MIRROR
#include "trader_mirror_policy.h"
#endif
// Verify that the transaction ends with our matching balance check. Both calls
// must be top-level. The vault stays locked through every intervening swap instruction.
static uint64_t route_pair(const SolParameters *p,bool finish) {
    const SolAccountInfo *v=p->ka+11;
    REQUIRE(key_matches(v->key,IX_SYSVAR) && v->data_len>=6,BAD_INSTRUCTION);
    unsigned total=u16(v->data),current=u16(v->data+v->data_len-2);
    REQUIRE(total>=2 && 2+2*total<=v->data_len && current<total &&
            (finish?current==total-1:current<total-1),BAD_INSTRUCTION);
    for(unsigned pass=0;pass<2;pass++) {
        unsigned i=pass?total-1:current;
        unsigned offset=u16(v->data+2+2*i);
        unsigned n=p->ka_num;
        REQUIRE(offset+2+33*n+34+p->data_len<=v->data_len-2 && u16(v->data+offset)==n,BAD_INSTRUCTION);
        const uint8_t *metas=v->data+offset+2;
        for(unsigned j=0;j<n;j++) REQUIRE(key_matches(p->ka[j].key,metas+33*j+1),BAD_ACCOUNT);
        const uint8_t *id=metas+33*n;
        unsigned op=p->data[0]+(pass && !finish?2:0);
        REQUIRE(key_matches(p->program_id,id) && u16(id+32)==p->data_len && id[34]==op &&
                sol_memcmp(id+35,p->data+1,p->data_len-1)==0,BAD_INSTRUCTION);
    }
    return SUCCESS;
}
// Atomic delivery versus payment. The signing manager attests to the observed source fill,
// quote and amounts. The counterparty must deliver the purchased asset into the vault.
static uint64_t mirror(const SolParameters *p,const SolSignerSeeds *signer) {
    SolAccountInfo *a=p->ka,*s=a+1;
    bool routed=p->data[0]>=8,finish=p->data[0]>=10;
    unsigned original_accounts=routed?12:11;
#ifdef TRENCHV_GUARDED_MIRROR
    REQUIRE(p->ka_num==original_accounts+3 && p->data_len==42,BAD_INSTRUCTION);
#else
    REQUIRE(p->ka_num==original_accounts && p->data_len==42,BAD_INSTRUCTION);
#endif
    if(routed) CHECK(route_pair(p,finish));
    REQUIRE(key_matches(a[10].key,TOKEN22.x) && a[10].executable,BAD_ACCOUNT);
    REQUIRE(a[0].is_signer && key_matches(a[0].key,s->data+MIRROR_SIGNER) && a[2].is_signer &&
            a[8].executable && key_matches(a[8].key,TOKEN.x),BAD_SIGNER);
    REQUIRE(spl(a+9,82) && key_matches(a[9].key,s->data+SHARE_MINT) && read_u64(a[9].data+36)>0,BAD_STATE);
    unsigned index=p->data[1],count=s->data[ASSET_COUNT];
    uint64_t seq=read_u64(p->data+2),slot=read_u64(p->data+10),cap=read_u64(p->data+18);
    uint64_t pay=read_u64(p->data+26),receive=read_u64(p->data+34);
    Clock clock;CHECK(sol_get_clock_sysvar(&clock));
    uint32_t seed_slot;sol_memcpy(&seed_slot,s->data+SEED_SLOT,sizeof(seed_slot));
    REQUIRE(slot>seed_slot && slot<=clock.slot && clock.slot-slot<=150 && seq>read_u64(s->data+SEQUENCE),BAD_TIME);
    REQUIRE(cap>=100000000000ULL && pay && receive,BAD_QUOTE); // pre-fill cap, in micro-USD
    REQUIRE(index>0 && index<=count && index<MAX_ASSETS && listed(a+3,s,0),BAD_ACCOUNT);
    REQUIRE(supported_token(a+7,true) && key_matches(a[4].owner,a[7].owner->x) && a[7].data[45]==1 && a[7].data[46]==0 &&
            !key_matches(a[7].key,USDC) && !key_matches(a[7].key,s->data+SHARE_MINT),BAD_ACCOUNT);
    REQUIRE(clean_custody(a+4,s->key,a[7].key->x) && !key_matches(a[2].key,s->key->x),BAD_ACCOUNT);
    // The advance authenticates both taker token accounts. Matching the last instruction's
    // keys binds them for settlement even if the router has since closed those empty accounts.
    if(!finish) REQUIRE(account_for(a+5,a[2].key,USDC) && account_for(a+6,a[2].key,a[7].key->x),BAD_ACCOUNT);
    bool buy=p->data[0]==3 || p->data[0]==8 || p->data[0]==10;
#ifdef TRENCHV_GUARDED_MIRROR
    CHECK(verify_mirror_policy(p,original_accounts,a+2));
    CHECK(verified_asset(p,a+original_accounts+2,a[7].key->x,clock.slot));
    if(!finish) {
        CHECK(charge_mirror_policy(a+original_accounts,buy,pay,amount(buy?a+3:a+4)));
        CHECK(charge_asset_trade(a+original_accounts+2,buy,pay,receive));
    }
#endif
    if(index==count) {
        REQUIRE(buy,BAD_STATE);
        for(unsigned i=1;i<count;i++) REQUIRE(!key_matches(a[7].key,entry(s,i)),BAD_ACCOUNT);
        sol_memcpy(entry(s,index),a[7].key->x,32);sol_memcpy(entry(s,index)+32,a[4].key->x,32);
        s->data[ASSET_COUNT]++;
    } else REQUIRE(listed(a+4,s,index),BAD_ACCOUNT);
    SolAccountInfo *incoming=buy?a+4:a+3;
    if (routed && !finish) {
        REQUIRE(receive<=UINT64_MAX-amount(incoming),BAD_AMOUNT);
        write_u64(s->data+RECEIPT,amount(incoming)+receive);
        s->data[LOCK]=p->data[0];
        return token_op(3,pay,buy?a+3:a+4,buy?a+5:a+6,s,signer);
    }
    if (finish) {
        REQUIRE(s->data[LOCK]==p->data[0]-2 && amount(incoming)>=read_u64(s->data+RECEIPT),BAD_QUOTE);
        s->data[LOCK]=0;
    } else {
        CHECK(token_op(3,receive,buy?a+6:a+5,incoming,a+2,0));
        CHECK(token_op(3,pay,buy?a+3:a+4,buy?a+5:a+6,s,signer));
    }
    write_u64(s->data+SEQUENCE,seq);
    return SUCCESS;
}
uint64_t entrypoint(const uint8_t *input) {
    // Eight-asset guarded cash quotes also include seven asset price accounts.
#ifdef TRENCHV_GUARDED_MIRROR
    SolAccountInfo a[24];
#else
    SolAccountInfo a[23];
#endif
    SolParameters p={.ka=a};
    REQUIRE(sol_deserialize(input,&p,SOL_ARRAY_SIZE(a)) && p.data_len>0,BAD_INSTRUCTION);
    if(p.data[0]==12) {
        REQUIRE(p.ka_num==3 && p.data_len==33 && wallet_signer(a) && system_program(a+2) &&
                sol_memcmp(p.data+1,SYSTEM_ID.x,32)!=0,BAD_INSTRUCTION);
        uint8_t bump;SolSignerSeed seeds[]={{SETTINGS,sizeof(SETTINGS)-1},{a[0].key->x,32},{&bump,1}};
        CHECK(check_pda(a+1,p.program_id,seeds,2,&bump));
        uint64_t rent;CHECK(minimum_balance(72,&rent));CHECK(initialize_pda(a,a+1,p.program_id,seeds,3,72,rent));
        sol_memcpy(a[1].data,CONFIG,8);sol_memcpy(a[1].data+8,a[0].key->x,32);sol_memcpy(a[1].data+40,p.data+1,32);
        return SUCCESS;
    }
    if(p.data[0]==0) return initialize(&p);
    REQUIRE(p.ka_num>=2 && program_account(a+1,p.program_id,STATE_LEN,TAG),BAD_ACCOUNT);
    SolAccountInfo *s=a+1;uint8_t bump;
    if(s->data[LOCK]) REQUIRE(p.data[0]==10 || p.data[0]==11,BAD_STATE);
    SolSignerSeed seeds[]={{PREFIX,sizeof(PREFIX)-1},{s->data+MANAGER,32},{s->data+TARGET,32},{&bump,1}};
    CHECK(check_pda(s,p.program_id,seeds,3,&bump));
    SolSignerSeeds signer={seeds,4};
#ifdef TRENCHV_SHARE_METADATA_V1
    if(p.data[0]==14) {
        REQUIRE(key_matches(&BRAND_MANAGER,s->data+MANAGER),BAD_ACCOUNT);
        return publish_share_metadata(&p,s->data+SHARE_MINT,false,&signer);
    }
#endif
    if(p.data[0]==1 || p.data[0]==2) return exchange_shares(&p,&signer,p.data[0]==1);
#ifdef TRENCHV_BASKET_DIRECT_EXIT
    if(p.data[0]==17) return exchange_shares(&p,&signer,false);
#endif
    if(p.data[0]==6 || p.data[0]==7) {
#ifdef TRENCHV_GUARDED_MIRROR
        unsigned count=s->data[ASSET_COUNT],original_accounts=7+count;
        REQUIRE(count>=1 && count<=MAX_ASSETS && p.ka_num==original_accounts+2+count-1 &&
                p.data_len==25+16*(count-1),BAD_INSTRUCTION);
        CHECK(verify_mirror_policy(&p,original_accounts,a));
        Clock clock;CHECK(sol_get_clock_sysvar(&clock));
        for(unsigned i=1;i<count;i++) {
            const SolAccountInfo *asset=a+original_accounts+1+i;
            uint64_t units=read_u64(p.data+33+16*(i-1)),quote=read_u64(p.data+25+16*(i-1)),low,high;
            CHECK(verified_asset(&p,asset,entry(s,i),clock.slot));
            CHECK(bounded_asset_value(asset,units,false,&low));CHECK(bounded_asset_value(asset,units,true,&high));
            REQUIRE(quote>=low && quote<=high,BAD_QUOTE);
        }
        p.ka_num=original_accounts;
#endif
        return cash_deal(&p,&signer,p.data[0]==6);
    }
#ifdef TRENCHV_GUARDED_MIRROR
    if(p.data[0]==15) return set_mirror_policy(&p);
    if(p.data[0]==16) return set_asset_policy(&p);
#endif
    REQUIRE(s->is_writable,BAD_ACCOUNT);
    if(p.data[0]==13) {
        REQUIRE(p.ka_num==2 && p.data_len==33 && a[0].is_signer && key_matches(a[0].key,s->data+MANAGER),BAD_SIGNER);
        sol_memcpy(s->data+MIRROR_SIGNER,p.data+1,32);return SUCCESS;
    }
    if(p.data[0]==3 || p.data[0]==4 || (p.data[0]>=8 && p.data[0]<=11)) return mirror(&p,&signer);
    if(p.data[0]==5) {
        REQUIRE(p.data_len==2 && p.ka_num==3 && p.data[1]>0 && p.data[1]<s->data[ASSET_COUNT],BAD_INSTRUCTION);
        unsigned i=p.data[1];REQUIRE(listed(a+2,s,i) && amount(a+2)==0,BAD_STATE);
        unsigned last=--s->data[ASSET_COUNT];
        if(i!=last) sol_memcpy(entry(s,i),entry(s,last),64);
        return SUCCESS;
    }
    return BAD_INSTRUCTION;
}

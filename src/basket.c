#include "../src/sbf_common.h"
#include <sol/sha.h>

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
enum { FIRST_LEG=73, LEG_SIZE=72, MAX_LEGS=10 };
static const uint8_t TAG[]="TVBASK01", ROOT[]="basket", MINT_PREFIX[]="basket-share";
static const SolPubkey TOKEN={{6,221,246,225,215,101,161,147,217,203,225,70,206,235,121,172,28,180,133,237,95,91,55,145,58,140,245,133,126,255,0,169}};
static const SolPubkey ATA={{140,151,37,143,78,36,137,241,187,61,16,41,20,142,13,131,11,90,19,153,218,255,16,132,4,142,123,216,219,233,248,89}};
static const SolPubkey TRADER_PROGRAM={{147,188,226,223,254,214,22,25,228,71,228,157,136,98,170,238,74,31,0,251,11,114,76,5,12,23,118,69,86,7,155,4}};
static const SolPubkey MANAGER={{105,174,73,113,27,31,19,31,229,220,59,160,47,109,57,94,170,247,215,132,237,245,61,178,142,126,184,186,233,69,24,75}};
#ifdef TRENCHV_SHARE_METADATA_V1
#include "../metadata-v1/share_metadata.h"
#endif

static bool token_account(const SolAccountInfo *a,const SolPubkey *owner,const uint8_t *mint) {
    return !a->executable && a->is_writable && key_matches(a->owner,TOKEN.x) && a->data_len==165 &&
        a->data[108]==1 && key_matches(owner,a->data+32) && !sol_memcmp(a->data,mint,32);
}
static bool ordered(const uint8_t *left,const uint8_t *right) {
    for(unsigned i=0;i<32;i++) if(left[i]!=right[i])return left[i]<right[i];
    return false;
}
static uint64_t initialize(const SolParameters *p) {
    REQUIRE(p->data_len>=2,BAD_INSTRUCTION);
    unsigned count=p->data[1],size=FIRST_LEG+count*LEG_SIZE;
    REQUIRE(count>=2 && count<=MAX_LEGS && p->data_len==2+8*count && p->ka_num==5+count,BAD_INSTRUCTION);
    SolAccountInfo *a=p->ka;
    REQUIRE(wallet_signer(a) && system_program(a+3) && key_matches(a[4].key,TOKEN.x) && a[4].executable,BAD_SIGNER);
    uint8_t recipe[40*MAX_LEGS],digest[32];
    for(unsigned i=0;i<count;i++) {
        const SolAccountInfo *vault=a+5+i;
        // Trader program's initialize is the only creator of this state format and
        // records the immutable, canonical mint PDA at byte 72.
        REQUIRE(program_account(vault,&TRADER_PROGRAM,672,(const uint8_t*)"TVSHARE1") &&
                key_matches(&MANAGER,vault->data+8),BAD_ACCOUNT);
        const uint8_t *mint=vault->data+72;
        REQUIRE(!i || ordered(recipe+(i-1)*40,mint),BAD_ACCOUNT);
        REQUIRE(read_u64(p->data+2+i*8)>0,BAD_AMOUNT);
        sol_memcpy(recipe+i*40,mint,32);sol_memcpy(recipe+i*40+32,p->data+2+i*8,8);
    }
    SolBytes hash_input={recipe,40*count};CHECK(sol_sha256(&hash_input,1,digest));
    uint8_t bump,mint_bump;
    SolSignerSeed seeds[]={{ROOT,sizeof(ROOT)-1},{digest,32},{&bump,1}};
    SolSignerSeed mint_seeds[]={{MINT_PREFIX,sizeof(MINT_PREFIX)-1},{a[1].key->x,32},{&mint_bump,1}};
    CHECK(check_pda(a+1,p->program_id,seeds,2,&bump));
    CHECK(check_pda(a+2,p->program_id,mint_seeds,2,&mint_bump));
    uint64_t rent;CHECK(minimum_balance(size,&rent));
    CHECK(initialize_pda(a,a+1,p->program_id,seeds,3,size,rent));
    CHECK(minimum_balance(82,&rent));CHECK(initialize_pda(a,a+2,&TOKEN,mint_seeds,3,82,rent));
    uint8_t init[35]={20,6};sol_memcpy(init+2,a[1].key->x,32);
    SolAccountMeta meta={a[2].key,true,false};SolAccountInfo info=a[2];info.data_len=82;
    SolInstruction ix={(SolPubkey*)&TOKEN,&meta,1,init,sizeof(init)};CHECK(sol_invoke(&ix,&info,1));
    uint8_t *state=a[1].data;sol_memcpy(state,TAG,8);state[8]=count;
    sol_memcpy(state+9,digest,32);sol_memcpy(state+41,a[2].key->x,32);
    for(unsigned i=0;i<count;i++) {
        uint8_t *entry=state+FIRST_LEG+i*LEG_SIZE;sol_memcpy(entry,recipe+i*40,40);
        SolSignerSeed custody_seeds[]={{a[1].key->x,32},{TOKEN.x,32},{entry,32}};
        SolPubkey custody;uint8_t ignored;
        CHECK(sol_try_find_program_address(custody_seeds,3,&ATA,&custody,&ignored));
        sol_memcpy(entry+40,custody.x,32);
    }
    return SUCCESS;
}
static uint64_t exchange(const SolParameters *p,bool deposit) {
    SolAccountInfo *a=p->ka,*state=a+1;
    REQUIRE(p->ka_num>=9 && state->data_len>=FIRST_LEG,BAD_INSTRUCTION);
    unsigned count=state->data[8];
    REQUIRE(count>=2 && count<=MAX_LEGS && program_account(state,p->program_id,FIRST_LEG+count*LEG_SIZE,TAG),BAD_STATE);
    REQUIRE(p->ka_num==5+count*2 && p->data_len==9+count*8,BAD_INSTRUCTION);
    REQUIRE(a[0].is_signer && !key_matches(a[0].key,state->key->x) &&
            key_matches(a[4].key,TOKEN.x) && a[4].executable &&
            a[2].is_writable && key_matches(a[2].key,state->data+41) && key_matches(a[2].owner,TOKEN.x) &&
            a[2].data_len==82 && token_account(a+3,a[0].key,a[2].key->x),BAD_ACCOUNT);
    uint8_t bump;
    SolSignerSeed seeds[]={{ROOT,sizeof(ROOT)-1},{state->data+9,32},{&bump,1}};
    CHECK(check_pda(state,p->program_id,seeds,2,&bump));
    SolSignerSeeds signer={seeds,3};
    uint64_t shares=read_u64(p->data+1),supply=read_u64(a[2].data+36);
    REQUIRE(shares>0 && (deposit ? shares<=UINT64_MAX-supply : shares<=supply),BAD_AMOUNT);
    REQUIRE(supply || shares>=1000000,BAD_AMOUNT);
    bool any=false;
    for(unsigned i=0;i<count;i++) {
        const uint8_t *entry=state->data+FIRST_LEG+i*LEG_SIZE;
        const SolAccountInfo *custody=a+5+i*2,*user=custody+1;
        REQUIRE(key_matches(custody->key,entry+40) && token_account(custody,state->key,entry) &&
                custody->data[72]==0 && custody->data[109]==0 && custody->data[129]==0 &&
                token_account(user,a[0].key,entry),BAD_ACCOUNT);
        uint64_t balance=read_u64(custody->data+64),units,limit=read_u64(p->data+9+8*i);
        CHECK(proportional(supply?balance:read_u64(entry+32),shares,supply?supply:1000000,deposit,&units));
        REQUIRE(deposit ? units>0 && units<=limit : units>=limit,BAD_QUOTE);
        any|=units>0;
        CHECK(token_op(3,units,deposit?user:custody,deposit?custody:user,deposit?a:state,deposit?0:&signer));
    }
    REQUIRE(any,BAD_AMOUNT);
    return deposit?token_op(7,shares,a+2,a+3,state,&signer):token_op(8,shares,a+3,a+2,a,0);
}

#ifdef TRENCHV_BASKET_DIRECT_EXIT
#include "direct-exit/basket-redeem.h"
#endif

uint64_t entrypoint(const uint8_t *input) {
#ifdef TRENCHV_BASKET_DIRECT_EXIT
    // The ABI counts duplicate account occurrences (e.g. one USDC destination
    // for all legs). The SDK silently truncates if given a smaller ka buffer.
    REQUIRE(input,BAD_INSTRUCTION);
    uint64_t occurrences=read_u64(input);
    REQUIRE(occurrences>0 && occurrences<=DIRECT_MAX_ACCOUNTS,BAD_INSTRUCTION);
    SolAccountInfo *accounts=sol_calloc(occurrences,sizeof(*accounts));
    REQUIRE(accounts,BAD_ACCOUNT);
    SolParameters p={.ka=accounts};
    REQUIRE(sol_deserialize(input,&p,occurrences) && p.data_len,BAD_INSTRUCTION);
#else
    SolAccountInfo accounts[5+2*MAX_LEGS];SolParameters p={.ka=accounts};
    REQUIRE(sol_deserialize(input,&p,5+2*MAX_LEGS) && p.data_len,BAD_INSTRUCTION);
#endif
    switch(p.data[0]) {
        case 0:return initialize(&p);
        case 1:case 2:return exchange(&p,p.data[0]==1);
#ifdef TRENCHV_BASKET_DIRECT_EXIT
        case 4:return redeem_underlying(&p);
#endif
#ifdef TRENCHV_SHARE_METADATA_V1
        case 3: {
            REQUIRE(p.ka_num==7 && accounts[1].data_len>=FIRST_LEG,BAD_ACCOUNT);
            const SolAccountInfo *state=accounts+1;
            unsigned count=state->data[8];
            REQUIRE(count>=2 && count<=MAX_LEGS && program_account(state,p.program_id,FIRST_LEG+count*LEG_SIZE,TAG),BAD_STATE);
            uint8_t bump;
            SolSignerSeed seeds[]={{ROOT,sizeof(ROOT)-1},{state->data+9,32},{&bump,1}};
            CHECK(check_pda(state,p.program_id,seeds,2,&bump));
            SolSignerSeeds signer={seeds,3};
            return publish_share_metadata(&p,state->data+41,true,&signer);
        }
#endif
        default:return BAD_INSTRUCTION;
    }
}

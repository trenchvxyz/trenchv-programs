#include "sbf_common.h"
#define DEFERRED_PROFIT_RELEASE
#if defined(BACKED_RELEASE) && (!defined(TRADER_FUNDED_RELEASE) || !defined(LEVERAGE_RELEASE) || !defined(DOUBLE_RELEASE))
#error "Backed settlement requires the legacy trader-funded, leverage and double instruction layouts."
#endif

// All keys are 32 bytes; all integer fields below are unsigned little endian.
enum { RESERVE_LEN=128, R_ORIGIN=8, R_ADMIN=40, R_ORACLE=72, R_CAP=104, R_RENT=112, R_COUNT=120 };
enum { LP_RESERVE_LEN=160, R_SUPPLY=128, R_LOCKED=136, R_NONCE=144, R_GENERATION=152 };
enum { CLAIMS_RESERVE_LEN=184, R_PRINCIPAL=160, R_OWED=168, R_LEGACY_CASH=176 };
enum { MARKET_LEN=192, M_ORIGIN=8, M_INDEX=40, M_RESERVE=72,
       M_NONCE=144, M_SLOT=152, M_PRICE=160, M_COUNT=168, M_RENT=176, M_EPOCH=184 };
enum { POSITION_LEN=144, P_MARKET=8, P_USER=40, P_NONCE=72, P_AMOUNT=80,
       P_ENTRY=88, P_TARGET=96, P_SIDE=104, P_STATE=105, P_RENT=112, P_ENTRY_SLOT=120, P_MIN=128, P_MAX=136 };
enum { OBS_LEN=112, O_MARKET=8, O_PAYER=40, O_EPOCH=72, O_COUNT=80, O_SLOT=88, O_PRICE=96 };
enum { ENTERING=1, ACTIVE=2, EXITING=3, RETIRED=4 };
enum { PROFIT_OWED=5 };
#ifdef LEVERAGE_RELEASE
enum { OPEN_TRIPLE=22, P_MULTIPLE=106 };
#ifdef DOUBLE_RELEASE
enum { OPEN_DOUBLE=23 };
#endif
static uint8_t order_multiple(uint8_t opcode) {
#ifdef DOUBLE_RELEASE
    if(opcode==OPEN_DOUBLE) return 2;
#endif
    return opcode==OPEN_TRIPLE?3:0;
}
#endif
enum { EPOCH_SLOTS=128, PUBLISH_GRACE=64, FINALITY_LAG=32, OUTAGE_SLOTS=4096 };
static const uint64_t TICKET_LIMIT=1000000000, PRICE_LIMIT=10000000000ULL;
static const uint8_t RESERVE_TAG[]="PVOVLT01", MARKET_TAG[]="PVOPEN01", POS_TAG[]="PVOPOS01", OBS_TAG[]="PVOMRK01";
static const uint8_t RESERVE_SEED[]="reserve";
static const uint8_t MARKET_SEED[]="market", POS_SEED[]="position", OBS_SEED[]="observation";
static const uint8_t ZERO[32]={0}, LP_TAG[]="PVOVLT02";
static const uint8_t CLAIMS_TAG[]="PVOVLT03", FIXED_TAG[]="PVOLP002", DEBT_TAG[]="PVODEBT1";
#ifdef TRADER_FUNDED_RELEASE
static const uint8_t UNMATCHED_TAG[]="PVOVLT04";
#ifdef BACKED_RELEASE
enum { BACKED_LEN=192, R_SPONSOR_FREE=184, P_SPONSOR_STAKE=107,
       ACTIVATE_BACKED=24, DEPOSIT_SPONSOR=25, WITHDRAW_SPONSOR=26,
       OPEN_BACKED_ONE=27, OPEN_BACKED_TWO=28, OPEN_BACKED_THREE=29 };
static const uint8_t BACKED_TAG[]="PVOVLT05";
static bool backed(const SolAccountInfo *r) {
    return r->data_len==BACKED_LEN && sol_memcmp(r->data,BACKED_TAG,8)==0;
}
#define HAS_CLAIMS_LAYOUT(r) ((r)->data_len==CLAIMS_RESERVE_LEN || backed(r))
#else
#define HAS_CLAIMS_LAYOUT(r) ((r)->data_len==CLAIMS_RESERVE_LEN)
#endif
static bool trader_funded(const SolAccountInfo *r) {
    return r->data_len==CLAIMS_RESERVE_LEN && sol_memcmp(r->data,UNMATCHED_TAG,8)==0;
}
#endif
#ifndef HAS_CLAIMS_LAYOUT
#define HAS_CLAIMS_LAYOUT(r) ((r)->data_len==CLAIMS_RESERVE_LEN)
#endif

static uint64_t val(const SolAccountInfo *a, int offset) { return read_u64(a->data+offset); }
static void put(const SolAccountInfo *a, int offset, uint64_t n) { write_u64(a->data+offset,n); }
static bool has_key(const SolAccountInfo *a, int offset, const SolAccountInfo *other) {
    return key_matches(other->key,a->data+offset);
}
static uint64_t send_lamports(const SolAccountInfo *from, const SolAccountInfo *to, uint64_t amount) {
    REQUIRE(from->is_writable && to->is_writable && !to->executable && !key_matches(from->key,to->key->x), BAD_ACCOUNT);
    REQUIRE(*from->lamports>=amount && *to->lamports<=UINT64_MAX-amount,BAD_AMOUNT);
    *from->lamports-=amount;
    *to->lamports+=amount;
    return SUCCESS;
}
static uint64_t account_rent(const SolAccountInfo *a, int offset, uint64_t size, uint64_t *rent) {
    CHECK(minimum_balance(size,rent));
    if (*rent < val(a,offset)) *rent=val(a,offset);
    return SUCCESS;
}
static uint64_t reserve_ok(const SolAccountInfo *r, const SolPubkey *program) {
    REQUIRE(program_account(r,program,RESERVE_LEN,RESERVE_TAG) || program_account(r,program,LP_RESERVE_LEN,LP_TAG) ||
#ifdef BACKED_RELEASE
            program_account(r,program,BACKED_LEN,BACKED_TAG) ||
#endif
#ifdef TRADER_FUNDED_RELEASE
            program_account(r,program,CLAIMS_RESERVE_LEN,UNMATCHED_TAG) ||
#endif
            program_account(r,program,CLAIMS_RESERVE_LEN,CLAIMS_TAG),BAD_ACCOUNT);
    SolSignerSeed seeds[]={{RESERVE_SEED,7},{r->data+R_ORIGIN,32}};
    uint8_t bump;
    return check_pda(r,program,seeds,2,&bump);
}
static uint64_t market_identity(const SolAccountInfo *m, const SolAccountInfo *r, const SolPubkey *program) {
    CHECK(reserve_ok(r,program));
    REQUIRE(program_account(m,program,MARKET_LEN,MARKET_TAG) && has_key(m,M_RESERVE,r) &&
            sol_memcmp(m->data+M_ORIGIN,r->data+R_ORIGIN,32)==0,BAD_ACCOUNT);
    SolSignerSeed seeds[]={{MARKET_SEED,6},{m->data+M_ORIGIN,32},{m->data+M_INDEX,32}};
    uint8_t bump;
    return check_pda(m,program,seeds,3,&bump);
}
static uint64_t market_ok(const SolAccountInfo *m, const SolAccountInfo *r, const SolPubkey *program) {
    REQUIRE(m->is_writable,BAD_ACCOUNT);
    return market_identity(m,r,program);
}
// This reserve may contain v2 holders' crystallized equity. They retain a
// separate claim against that balance even while newer trades are open.
static uint64_t tradable_cash(const SolAccountInfo *r,uint64_t *free) {
    uint64_t rent;
    CHECK(account_rent(r,R_RENT,r->data_len,&rent));
    REQUIRE(*r->lamports>=rent,BAD_RENT);
    uint64_t cash=*r->lamports-rent;
    if(HAS_CLAIMS_LAYOUT(r)) {
        uint64_t legacy=val(r,R_LEGACY_CASH);
        REQUIRE(cash>=legacy,BAD_STATE);
        cash-=legacy;
    }
    *free=cash;
    return SUCCESS;
}
static uint64_t position_ok(const SolAccountInfo *p, const SolAccountInfo *m, const SolPubkey *program) {
    REQUIRE(p->is_writable && program_account(p,program,POSITION_LEN,POS_TAG) && has_key(p,P_MARKET,m),BAD_ACCOUNT);
    REQUIRE(p->data[P_STATE]!=RETIRED,BAD_STATE);
    SolSignerSeed seeds[]={{POS_SEED,8},{m->key->x,32},{p->data+P_USER,32},{p->data+P_NONCE,8}};
    uint8_t bump;
    return check_pda(p,program,seeds,4,&bump);
}
static uint64_t observation_key(const SolAccountInfo *o, const SolAccountInfo *m, const SolPubkey *program,
                                const uint8_t *epoch, uint8_t *bump) {
    SolSignerSeed seeds[]={{OBS_SEED,11},{m->key->x,32},{epoch,8}};
    REQUIRE(o->is_writable,BAD_ACCOUNT);
    return check_pda(o,program,seeds,3,bump);
}
static uint64_t observation_ok(const SolAccountInfo *o, const SolAccountInfo *m, const SolPubkey *program, uint64_t epoch) {
    REQUIRE(program_account(o,program,OBS_LEN,OBS_TAG) && has_key(o,O_MARKET,m) && val(o,O_EPOCH)==epoch &&
            val(o,O_COUNT)>0,BAD_ACCOUNT);
    return SUCCESS;
}
static uint64_t join_observation(const SolAccountInfo *o, const SolAccountInfo *m, const SolAccountInfo *payer,
                                 const SolPubkey *program, const uint8_t *epoch) {
    uint8_t bump;
    CHECK(observation_key(o,m,program,epoch,&bump));
    if (system_account(o)) {
        uint64_t rent;
        CHECK(minimum_balance(OBS_LEN,&rent));
        SolSignerSeed seeds[]={{OBS_SEED,11},{m->key->x,32},{epoch,8},{&bump,1}};
        CHECK(initialize_pda(payer,o,program,seeds,4,OBS_LEN,rent));
        sol_memcpy(o->data,OBS_TAG,8);
        sol_memcpy(o->data+O_MARKET,m->key->x,32);
        sol_memcpy(o->data+O_PAYER,payer->key->x,32);
        sol_memcpy(o->data+O_EPOCH,epoch,8);
    } else {
        CHECK(observation_ok(o,m,program,read_u64(epoch)));
        REQUIRE(val(o,O_SLOT)==0,BAD_STATE);
    }
    REQUIRE(val(o,O_COUNT)<UINT64_MAX,BAD_STATE);
    put(o,O_COUNT,val(o,O_COUNT)+1);
    return SUCCESS;
}
static bool outage(const SolAccountInfo *m, uint64_t now) {
    const uint64_t slot=val(m,M_SLOT);
    return slot!=0 && now>slot && now-slot>OUTAGE_SLOTS;
}
static bool before_deadline(uint64_t slot, uint64_t epoch) {
    // A source epoch comes from a runtime-bounded slot or an internally validated intent.
    return slot/EPOCH_SLOTS<=epoch ||
           (slot/EPOCH_SLOTS==epoch+1 && slot%EPOCH_SLOTS<PUBLISH_GRACE);
}
static uint64_t initialize_reserve(const SolParameters *s) {
    REQUIRE(s->ka_num==3 && s->data_len==41,BAD_INSTRUCTION);
    const SolAccountInfo *admin=s->ka, *r=s->ka+1;
    const uint8_t *oracle=s->data+1;
    const uint64_t cap=read_u64(s->data+33);
    REQUIRE(wallet_signer(admin) && system_program(s->ka+2),BAD_SIGNER);
    REQUIRE(sol_memcmp(oracle,ZERO,32)!=0,BAD_ACCOUNT);
    REQUIRE(cap<=TICKET_LIMIT,BAD_AMOUNT);
    uint8_t bump;
    SolSignerSeed seeds[]={{RESERVE_SEED,7},{admin->key->x,32},{&bump,1}};
    CHECK(check_pda(r,s->program_id,seeds,2,&bump));
    uint64_t rent;
    CHECK(minimum_balance(RESERVE_LEN,&rent));
    CHECK(initialize_pda(admin,r,s->program_id,seeds,3,RESERVE_LEN,rent));
    sol_memcpy(r->data,RESERVE_TAG,8);
    sol_memcpy(r->data+R_ORIGIN,admin->key->x,32);
    sol_memcpy(r->data+R_ADMIN,admin->key->x,32);
    sol_memcpy(r->data+R_ORACLE,oracle,32);
    put(r,R_CAP,cap); put(r,R_RENT,rent);
    return SUCCESS;
}
static uint64_t initialize(const SolParameters *s) {
    REQUIRE(s->ka_num==4 && s->data_len==33,BAD_INSTRUCTION);
    const SolAccountInfo *payer=s->ka, *m=s->ka+1, *r=s->ka+2;
    const uint8_t *index=s->data+1;
    REQUIRE(wallet_signer(payer) && system_program(s->ka+3),BAD_SIGNER);
    REQUIRE(sol_memcmp(index,ZERO,32)!=0,BAD_ACCOUNT);
    CHECK(reserve_ok(r,s->program_id));
    uint8_t bump;
    SolSignerSeed seeds[]={{MARKET_SEED,6},{r->data+R_ORIGIN,32},{index,32},{&bump,1}};
    CHECK(check_pda(m,s->program_id,seeds,3,&bump));
    uint64_t rent;
    CHECK(minimum_balance(MARKET_LEN,&rent));
    CHECK(initialize_pda(payer,m,s->program_id,seeds,4,MARKET_LEN,rent));
    sol_memcpy(m->data,MARKET_TAG,8);
    sol_memcpy(m->data+M_ORIGIN,r->data+R_ORIGIN,32);
    sol_memcpy(m->data+M_INDEX,index,32);
    sol_memcpy(m->data+M_RESERVE,r->key->x,32);
    put(m,M_RENT,rent);
    return SUCCESS;
}
static uint64_t publish_mark(const SolParameters *s) {
    REQUIRE(s->ka_num==4 && s->data_len==17,BAD_INSTRUCTION);
    const SolAccountInfo *oracle=s->ka, *m=s->ka+1, *o=s->ka+2, *r=s->ka+3;
    CHECK(market_ok(m,r,s->program_id));
    REQUIRE(oracle->is_signer && has_key(r,R_ORACLE,oracle),BAD_SIGNER);
    const uint64_t slot=read_u64(s->data+1), price=read_u64(s->data+9), epoch=slot/EPOCH_SLOTS;
    Clock c; CHECK(sol_get_clock_sysvar(&c));
    REQUIRE(slot>0 && c.slot>=slot && c.slot-slot>=FINALITY_LAG && c.slot-slot<=EPOCH_SLOTS &&
            before_deadline(c.slot,epoch),BAD_TIME);
    REQUIRE(price>0 && price<=PRICE_LIMIT && (val(m,M_SLOT)==0 || epoch>val(m,M_EPOCH)),BAD_QUOTE);
    REQUIRE(!outage(m,c.slot) || val(m,M_COUNT)==0,BAD_STATE);
    uint8_t epoch_bytes[8],bump;
    write_u64(epoch_bytes,epoch);
    CHECK(observation_key(o,m,s->program_id,epoch_bytes,&bump));
    if (!system_account(o)) {
        CHECK(observation_ok(o,m,s->program_id,epoch));
        REQUIRE(val(o,O_SLOT)==0,BAD_STATE);
        put(o,O_SLOT,slot); put(o,O_PRICE,price);
    }
    put(m,M_SLOT,slot); put(m,M_PRICE,price); put(m,M_EPOCH,epoch);
    return SUCCESS;
}
static uint64_t new_order(const SolParameters *s) {
    REQUIRE(s->ka_num==6 && s->data_len==42,BAD_INSTRUCTION);
    const SolAccountInfo *user=s->ka,*m=s->ka+1,*p=s->ka+2,*o=s->ka+3,*r=s->ka+5;
    REQUIRE(wallet_signer(user) && system_program(s->ka+4),BAD_SIGNER);
    CHECK(market_ok(m,r,s->program_id));
#ifdef LEVERAGE_RELEASE
    uint8_t side=s->data[1];
    const uint8_t *nonce=s->data+2, *target=s->data+18;
#else
    const uint8_t side=s->data[1], *nonce=s->data+2, *target=s->data+18;
#endif
#ifdef TRADER_FUNDED_RELEASE
    const bool matched=!trader_funded(r);
    const uint8_t expected_op=!matched?21:r->data_len==CLAIMS_RESERVE_LEN?20:2;
#ifdef BACKED_RELEASE
    const bool funded_mode=backed(r);
    uint64_t sponsor_used=0;
    if(funded_mode) {
        REQUIRE(s->data[0]>=OPEN_BACKED_ONE && s->data[0]<=OPEN_BACKED_THREE,BAD_STATE);
    } else
#endif
#ifdef LEVERAGE_RELEASE
    // Bind the reviewed payout and funding terms even if a reserve changes
    // modes between signing and landing. Codes 1/2, 3/4 and 5/6 select each
    // mode's long/short pair. Positions store only the canonical side.
    if(order_multiple(s->data[0])) {
        const uint8_t base=!matched?4:r->data_len==CLAIMS_RESERVE_LEN?2:0;
        REQUIRE(side==base+1 || side==base+2,BAD_STATE);
        side-=base;
    } else
#endif
    REQUIRE(s->data[0]==expected_op,BAD_STATE);
#else
    REQUIRE((s->data[0]==20)==(r->data_len==CLAIMS_RESERVE_LEN),BAD_STATE);
#endif
    const uint64_t amount=read_u64(s->data+10), low=read_u64(s->data+26), high=read_u64(s->data+34);
    const uint64_t next=val(m,M_NONCE);
    REQUIRE(side==1 || side==2,BAD_INSTRUCTION);
    REQUIRE(next==read_u64(nonce) && next<UINT64_MAX && val(m,M_COUNT)<UINT64_MAX,BAD_STATE);
    REQUIRE(r->is_writable && val(r,R_COUNT)<UINT64_MAX,BAD_STATE);
    REQUIRE(amount>0 && amount<=val(r,R_CAP),BAD_AMOUNT);
    REQUIRE(low>0 && low<=high && high<=PRICE_LIMIT,BAD_QUOTE);
    Clock c; CHECK(sol_get_clock_sysvar(&c));
    REQUIRE(val(m,M_SLOT)>0 && c.slot>=val(m,M_SLOT) && c.slot-val(m,M_SLOT)<=2*EPOCH_SLOTS &&
            read_u64(target)==c.slot/EPOCH_SLOTS+1,BAD_TIME);
    uint64_t cash,rent;
#ifdef TRADER_FUNDED_RELEASE
    if(matched) {
#endif
        CHECK(tradable_cash(r,&cash));
#ifdef BACKED_RELEASE
        if(funded_mode) {
            const uint64_t principal=val(r,R_PRINCIPAL),sponsor=val(r,R_SPONSOR_FREE);
            REQUIRE(cash>=principal && cash-principal>=sponsor,BAD_STATE);
            cash-=principal;
            const uint64_t fees=cash-sponsor;
            sponsor_used=amount>fees?amount-fees:0;
            REQUIRE(sponsor_used<=UINT32_MAX,BAD_AMOUNT);
        }
#endif
        REQUIRE(cash>=amount,RESERVE_DEPLETED);
#ifdef TRADER_FUNDED_RELEASE
    }
#endif
    uint8_t bump;
    SolSignerSeed seeds[]={{POS_SEED,8},{m->key->x,32},{user->key->x,32},{nonce,8},{&bump,1}};
    CHECK(check_pda(p,s->program_id,seeds,4,&bump));
    CHECK(minimum_balance(POSITION_LEN,&rent));
    CHECK(initialize_pda(user,p,s->program_id,seeds,5,POSITION_LEN,rent));
    SolAccountInfo expanded=*p; expanded.data_len=POSITION_LEN;
    CHECK(transfer_in(user,&expanded,amount));
    CHECK(join_observation(o,m,user,s->program_id,target));
#ifdef TRADER_FUNDED_RELEASE
    if(matched) {
#endif
        if (r->data_len>=LP_RESERVE_LEN) {
            REQUIRE(val(r,R_LOCKED)<=UINT64_MAX-amount,BAD_AMOUNT);
            put(r,R_LOCKED,val(r,R_LOCKED)+amount);
        }
        CHECK(send_lamports(r,p,amount));
#ifdef TRADER_FUNDED_RELEASE
    }
#endif
    sol_memcpy(p->data,POS_TAG,8);
    sol_memcpy(p->data+P_MARKET,m->key->x,32);
    sol_memcpy(p->data+P_USER,user->key->x,32);
    sol_memcpy(p->data+P_NONCE,nonce,8);
    sol_memcpy(p->data+P_TARGET,target,8);
    p->data[P_SIDE]=side; p->data[P_STATE]=ENTERING;
#ifdef LEVERAGE_RELEASE
    p->data[P_MULTIPLE]=order_multiple(s->data[0]);
#ifdef BACKED_RELEASE
    if(funded_mode) {
        p->data[P_MULTIPLE]=s->data[0]-OPEN_BACKED_ONE+1;
        if(p->data[P_MULTIPLE]==1)p->data[P_MULTIPLE]=0;
        put(r,R_SPONSOR_FREE,val(r,R_SPONSOR_FREE)-sponsor_used);
        // A stake is capped at one SOL and fits four bytes of position padding.
        for(int i=0;i<4;i++)p->data[P_SPONSOR_STAKE+i]=(uint8_t)(sponsor_used>>(8*i));
    }
#endif
#endif
    put(p,P_AMOUNT,amount); put(p,P_RENT,rent); put(p,P_MIN,low); put(p,P_MAX,high);
    put(m,M_NONCE,next+1); put(m,M_COUNT,val(m,M_COUNT)+1); put(r,R_COUNT,val(r,R_COUNT)+1);
    return SUCCESS;
}
static uint64_t request_close(const SolParameters *s) {
    REQUIRE(s->ka_num==6 && s->data_len==9,BAD_INSTRUCTION);
    const SolAccountInfo *user=s->ka,*m=s->ka+1,*p=s->ka+2,*o=s->ka+3,*r=s->ka+5;
    REQUIRE(wallet_signer(user) && system_program(s->ka+4),BAD_SIGNER);
    CHECK(market_ok(m,r,s->program_id)); CHECK(position_ok(p,m,s->program_id));
    REQUIRE(has_key(p,P_USER,user),BAD_SIGNER);
    REQUIRE(p->data[P_STATE]==ACTIVE,BAD_STATE);
    Clock c; CHECK(sol_get_clock_sysvar(&c));
    REQUIRE(!outage(m,c.slot) && read_u64(s->data+1)==c.slot/EPOCH_SLOTS+1,BAD_TIME);
    CHECK(join_observation(o,m,user,s->program_id,s->data+1));
    sol_memcpy(p->data+P_TARGET,s->data+1,8);
    // Store a single precommitted fallback mark for a missed exit epoch. Late
    // executors cannot choose to replace a published target mark with this one.
    put(p,P_MIN,val(m,M_PRICE)); put(p,P_MAX,val(m,M_SLOT));
    p->data[P_STATE]=EXITING;
    return SUCCESS;
}
static uint64_t settle(const SolAccountInfo *m, const SolAccountInfo *p, const SolAccountInfo *user, const SolAccountInfo *r,
                       uint64_t price, bool refund) {
    REQUIRE(has_key(p,P_USER,user) && user->is_writable && !user->executable && val(m,M_COUNT)>0 &&
            r->is_writable && val(r,R_COUNT)>0,BAD_ACCOUNT);
    const uint64_t amount=val(p,P_AMOUNT), entry=val(p,P_ENTRY);
#ifdef TRADER_FUNDED_RELEASE
    // Activation requires all previous positions to be settled. Every live
    // position for a trader-funded reserve therefore escrows exactly one stake.
    const bool matched=!trader_funded(r);
    const uint64_t escrow=matched?2*amount:amount;
    REQUIRE(amount>0 && amount<=TICKET_LIMIT && *p->lamports>=escrow,BAD_AMOUNT);
#else
    REQUIRE(amount>0 && amount<=TICKET_LIMIT && *p->lamports>=2*amount,BAD_AMOUNT);
#endif
    uint64_t payout=amount;
    if (!refund) {
        REQUIRE(entry>0 && price>0 && entry<=PRICE_LIMIT && price<=PRICE_LIMIT,BAD_QUOTE);
        const uint64_t change=price>=entry?price-entry:entry-price;
#ifdef LEVERAGE_RELEASE
        // Legacy position padding is zero. Scale the change before division so
        // fractional lamports round only once. scaled <= 3 * 10^10; the
        // uncapped product is bounded by amount * (entry - 1) < 10^19.
        const uint8_t stored=p->data[P_MULTIPLE];
#ifdef DOUBLE_RELEASE
        REQUIRE(stored==0 || stored==2 || stored==3,BAD_STATE);
        const uint64_t scaled=stored?(uint64_t)stored*change:change;
#else
        REQUIRE(stored==0 || stored==3,BAD_STATE);
        const uint64_t scaled=stored==3?3*change:change;
#endif
        const uint64_t pnl=scaled>=entry?amount:amount*scaled/entry;
#else
        // change < entry <= 10^10, and amount <= 10^9, so the product fits in u64.
        const uint64_t pnl=change>=entry?amount:amount*change/entry;
#endif
        payout=(price>=entry)==(p->data[P_SIDE]==1)?amount+pnl:amount-pnl;
    }
    if (r->data_len>=LP_RESERVE_LEN
#ifdef TRADER_FUNDED_RELEASE
            && matched
#endif
    ) {
        REQUIRE(val(r,R_LOCKED)>=amount,BAD_STATE);
        put(r,R_LOCKED,val(r,R_LOCKED)-amount);
    }
    p->data[P_STATE]=RETIRED;
    put(m,M_COUNT,val(m,M_COUNT)-1); put(r,R_COUNT,val(r,R_COUNT)-1);
#ifdef BACKED_RELEASE
    if(backed(r)) {
        uint64_t sponsor=0;
        for(int i=0;i<4;i++)sponsor|=(uint64_t)p->data[P_SPONSOR_STAKE+i]<<(8*i);
        REQUIRE(sponsor<=amount,BAD_STATE);
        // Fees absorb wins first. Sponsor recovers at most the principal
        // committed to this position; all losses earned by the reserve are fees.
        const uint64_t returned=escrow-payout,credit=returned<sponsor?returned:sponsor;
        REQUIRE(val(r,R_SPONSOR_FREE)<=UINT64_MAX-credit,BAD_STATE);
        put(r,R_SPONSOR_FREE,val(r,R_SPONSOR_FREE)+credit);
    }
#endif
    if (r->data_len==CLAIMS_RESERVE_LEN && payout>amount) {
        const uint64_t profit=payout-amount;
        uint64_t rent;
        Clock clock;
        CHECK(sol_get_clock_sysvar(&clock));
        CHECK(account_rent(p,P_RENT,POSITION_LEN,&rent));
        REQUIRE(val(r,R_OWED)<=UINT64_MAX-profit,BAD_AMOUNT);
        // Only a matched position owes collateral back to the reserve.
#ifdef TRADER_FUNDED_RELEASE
        if(matched)
#endif
        CHECK(send_lamports(p,r,amount));
        REQUIRE(*p->lamports>=rent && *p->lamports-rent>=amount,BAD_RENT);
        CHECK(send_lamports(p,user,*p->lamports-rent));
        put(r,R_OWED,val(r,R_OWED)+profit);
        sol_memcpy(p->data,DEBT_TAG,8); p->data[P_STATE]=PROFIT_OWED;
        put(p,P_TARGET,profit); put(p,P_MIN,price); put(p,P_MAX,clock.slot);
        return SUCCESS;
    }
#ifdef TRADER_FUNDED_RELEASE
    // On an unmatched loss only the lost fraction of the trader's stake
    // enters the reserve. A neutral result or an entry refund sends it zero.
    CHECK(send_lamports(p,r,escrow-payout));
#else
    CHECK(send_lamports(p,r,2*amount-payout));
#endif
    // Return position rent and any unsolicited lamports to the original wallet.
    return send_lamports(p,user,*p->lamports);
}
static uint64_t resolve(const SolParameters *s) {
    REQUIRE(s->ka_num==6 && s->data_len==1,BAD_INSTRUCTION);
    const SolAccountInfo *m=s->ka,*p=s->ka+1,*o=s->ka+2,*user=s->ka+3,*payer=s->ka+4,*r=s->ka+5;
    CHECK(market_ok(m,r,s->program_id)); CHECK(position_ok(p,m,s->program_id));
    const uint8_t status=p->data[P_STATE];
    REQUIRE(status==ENTERING || status==EXITING,BAD_STATE);
    REQUIRE(has_key(p,P_USER,user) && user->is_writable && !user->executable,BAD_ACCOUNT);
    const uint64_t epoch=val(p,P_TARGET);
    uint8_t bump;
    CHECK(observation_key(o,m,s->program_id,p->data+P_TARGET,&bump));
    CHECK(observation_ok(o,m,s->program_id,epoch));
    REQUIRE(has_key(o,O_PAYER,payer) && payer->is_writable && !payer->executable,BAD_ACCOUNT);
    Clock c; CHECK(sol_get_clock_sysvar(&c));
    const uint64_t price=val(o,O_PRICE), slot=val(o,O_SLOT);
    REQUIRE(slot!=0 || !before_deadline(c.slot,epoch),BAD_TIME);
    if (status==ENTERING) {
        if (slot==0 || price<val(p,P_MIN) || price>val(p,P_MAX)) {
            CHECK(settle(m,p,user,r,0,true));
        } else {
            put(p,P_ENTRY,price); put(p,P_ENTRY_SLOT,slot); p->data[P_STATE]=ACTIVE;
        }
    } else if (slot!=0) {
        CHECK(settle(m,p,user,r,price,false));
    } else {
        CHECK(settle(m,p,user,r,val(p,P_MIN),false));
    }
    put(o,O_COUNT,val(o,O_COUNT)-1);
    if (val(o,O_COUNT)==0) return send_lamports(o,payer,*o->lamports);
    return SUCCESS;
}
static uint64_t unwind(const SolParameters *s) {
    REQUIRE(s->ka_num==4 && s->data_len==1,BAD_INSTRUCTION);
    const SolAccountInfo *m=s->ka,*p=s->ka+1,*user=s->ka+2,*r=s->ka+3;
    CHECK(market_ok(m,r,s->program_id)); CHECK(position_ok(p,m,s->program_id));
    // Pending requests must resolve their own immutable epoch first.
    REQUIRE(p->data[P_STATE]==ACTIVE,BAD_STATE);
    Clock c; CHECK(sol_get_clock_sysvar(&c));
    REQUIRE(outage(m,c.slot),BAD_TIME);
    return settle(m,p,user,r,val(m,M_PRICE),false);
}
static uint64_t admin_action(const SolParameters *s) {
    const uint8_t op=s->data[0];
    REQUIRE((op==6 && s->ka_num==2 && s->data_len==9) || (op==7 && s->ka_num==2 && s->data_len==41) ||
            (op==8 && s->ka_num==3 && s->data_len==1),BAD_INSTRUCTION);
    const SolAccountInfo *admin=s->ka,*r=s->ka+1;
    CHECK(reserve_ok(r,s->program_id));
    REQUIRE(r->is_writable,BAD_ACCOUNT);
    REQUIRE(admin->is_signer && has_key(r,R_ADMIN,admin),BAD_SIGNER);
    if (op==6) {
        REQUIRE(r->data_len==RESERVE_LEN,BAD_STATE);
        uint64_t rent;
        CHECK(account_rent(r,R_RENT,r->data_len,&rent));
        const uint64_t amount=read_u64(s->data+1);
        REQUIRE(*r->lamports>=rent && amount<=*r->lamports-rent,RESERVE_DEPLETED);
        return send_lamports(r,admin,amount);
    }
    if (op==7) {
        const uint64_t cap=read_u64(s->data+33);
        REQUIRE(cap<=TICKET_LIMIT && sol_memcmp(s->data+1,ZERO,32)!=0,BAD_AMOUNT);
        put(r,R_CAP,cap); sol_memcpy(r->data+R_ORACLE,s->data+1,32);
        return SUCCESS;
    }
    const SolAccountInfo *next=s->ka+2;
    REQUIRE(next->is_signer && !next->executable && !key_matches(next->key,r->key->x),BAD_SIGNER);
    sol_memcpy(r->data+R_ADMIN,next->key->x,32);
    return SUCCESS;
}
#include "reserve_lp.h"
#include "reserve_claims.h"
#ifdef BACKED_RELEASE
#include "reserve_backed.h"
#endif

uint64_t entrypoint(const uint8_t *input) {
    SolAccountInfo accounts[6];
    SolParameters s={.ka=accounts};
    REQUIRE(sol_deserialize(input,&s,6) && s.data_len>0,BAD_INSTRUCTION);
    switch(s.data[0]) {
#ifdef BACKED_RELEASE
        case ACTIVATE_BACKED: return activate_backed(&s);
        case DEPOSIT_SPONSOR: case WITHDRAW_SPONSOR: return sponsor_capital(&s);
        case OPEN_BACKED_ONE: case OPEN_BACKED_TWO: case OPEN_BACKED_THREE: return new_order(&s);
#endif
        case 0: return initialize(&s);
        case 1: return publish_mark(&s);
#ifdef TRADER_FUNDED_RELEASE
        case 21:
#ifdef LEVERAGE_RELEASE
        case OPEN_TRIPLE:
#ifdef DOUBLE_RELEASE
        case OPEN_DOUBLE:
#endif
#endif
#endif
        case 2: case 20: return new_order(&s);
        case 3: return request_close(&s);
        case 4: return resolve(&s);
        case 5: return unwind(&s);
        case 6: case 7: case 8: return admin_action(&s);
        case 9: return initialize_reserve(&s);
        case 10: return activate_lp(&s);
        case 11: return deposit_lp(&s);
        case 12: case 13: return withdraw_lp(&s);
#ifdef TRADER_FUNDED_RELEASE
        case 19:
#endif
        case 14: return activate_claims(&s);
        case 15: return deposit_fixed(&s);
        case 16: return withdraw_fixed(&s);
        case 18: return pay_profit(&s);
        default: return BAD_INSTRUCTION;
    }
}

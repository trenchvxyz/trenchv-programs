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
enum { LOT_LEN=120, L_RESERVE=8, L_WALLET=40, L_NONCE=72, L_SHARES=80, L_BASIS=88, L_TIME=96, L_GENERATION=104, L_CREDIT=112 };
static const uint8_t LOT_TAG[]="PVOLP001", LOT_SEED[]="lp-lot";

static uint64_t lp_clock(uint64_t *now) {
    Clock c;
    CHECK(sol_get_clock_sysvar(&c));
    REQUIRE(c.unix_timestamp>=0,BAD_TIME);
    *now=(uint64_t)c.unix_timestamp;
    return SUCCESS;
}
static uint64_t liquid_cash(const SolAccountInfo *r,uint64_t *cash) {
    uint64_t floor;
    CHECK(account_rent(r,R_RENT,r->data_len,&floor));
    REQUIRE(*r->lamports>=floor,BAD_RENT);
    *cash=*r->lamports-floor;
    return SUCCESS;
}
static uint64_t create_lot(const SolParameters *s,uint64_t nonce,uint64_t shares,uint64_t basis,uint64_t gen) {
    const SolAccountInfo *user=s->ka,*r=s->ka+1,*lot=s->ka+2;
    uint8_t number[8],bump;
    uint64_t now,rent;
    write_u64(number,nonce);
    SolSignerSeed seeds[]={{LOT_SEED,sizeof(LOT_SEED)-1},{r->key->x,32},{user->key->x,32},{number,8},{&bump,1}};
    CHECK(check_pda(lot,s->program_id,seeds,4,&bump));
    CHECK(lp_clock(&now));
    CHECK(minimum_balance(LOT_LEN,&rent));
    CHECK(initialize_pda(user,lot,s->program_id,seeds,5,LOT_LEN,rent));
    sol_memcpy(lot->data,LOT_TAG,8);
    sol_memcpy(lot->data+L_RESERVE,r->key->x,32);
    sol_memcpy(lot->data+L_WALLET,user->key->x,32);
    put(lot,L_NONCE,nonce); put(lot,L_SHARES,shares); put(lot,L_BASIS,basis);
    put(lot,L_TIME,now); put(lot,L_GENERATION,gen);
    return SUCCESS;
}
static uint64_t activate_lp(const SolParameters *s) {
    REQUIRE(s->ka_num==4 && s->data_len==1,BAD_INSTRUCTION);
    const SolAccountInfo *user=s->ka,*r=s->ka+1;
    CHECK(reserve_ok(r,s->program_id));
    REQUIRE(r->data_len==RESERVE_LEN && val(r,R_COUNT)==0 && r->is_writable,BAD_STATE);
    REQUIRE(wallet_signer(user) && has_key(r,R_ADMIN,user) && system_program(s->ka+3),BAD_SIGNER);
    uint64_t old_rent=val(r,R_RENT),new_rent;
    CHECK(account_rent(r,R_RENT,LP_RESERVE_LEN,&new_rent));
    REQUIRE(*r->lamports>=old_rent,BAD_RENT);
    uint64_t founder=*r->lamports-old_rent;
    CHECK(create_lot(s,0,founder,founder,1));
    CHECK(transfer_in(user,r,new_rent-old_rent));
    // The SBF loader supplies up to 10 KiB of zeroed growth after account data.
    // Resizing is the final step after CPIs that use the original 128-byte view.
    write_u64(r->data-sizeof(uint64_t),LP_RESERVE_LEN);
    sol_memcpy(r->data,LP_TAG,8);
    put(r,R_SUPPLY,founder); put(r,R_LOCKED,0); put(r,R_NONCE,1); put(r,R_GENERATION,1); put(r,R_RENT,new_rent);
    return SUCCESS;
}
static uint64_t public_reserve(const SolParameters *s) {
    const SolAccountInfo *user=s->ka,*r=s->ka+1;
    CHECK(reserve_ok(r,s->program_id));
#ifdef DEFERRED_PROFIT_RELEASE
    REQUIRE(wallet_signer(user) && r->is_writable &&
            (r->data_len==LP_RESERVE_LEN || HAS_CLAIMS_LAYOUT(r)),BAD_STATE);
#else
    REQUIRE(wallet_signer(user) && r->is_writable && r->data_len==LP_RESERVE_LEN,BAD_STATE);
#endif
    return SUCCESS;
}
static uint64_t deposit_lp(const SolParameters *s) {
    REQUIRE(s->ka_num==4 && s->data_len==25 && system_program(s->ka+3),BAD_INSTRUCTION);
    CHECK(public_reserve(s));
    const SolAccountInfo *user=s->ka,*r=s->ka+1;
#ifdef DEFERRED_PROFIT_RELEASE
    REQUIRE(r->data_len==LP_RESERVE_LEN,BAD_STATE);
#endif
    uint64_t nonce=read_u64(s->data+1),amount=read_u64(s->data+9),minimum=read_u64(s->data+17);
    REQUIRE(nonce==val(r,R_NONCE) && nonce<UINT64_MAX && amount && minimum,BAD_AMOUNT);
    uint64_t supply=val(r,R_SUPPLY),gen=val(r,R_GENERATION),locked=val(r,R_LOCKED),cash,issued;
    CHECK(liquid_cash(r,&cash));
    REQUIRE(locked<=(UINT64_MAX-cash)/2,BAD_AMOUNT);
    // The maximum possible return of each matched stake is twice the reserve's posted amount.
    uint64_t upper=cash+2*locked;
    if (upper==0 && supply) {
        REQUIRE(gen<UINT64_MAX,BAD_STATE);
        supply=0; gen++;
    }
    uint64_t invested=amount;
    if (supply) {
        CHECK(proportional(amount,supply,upper,false,&issued));
        // Refund to this lot any lamports above the cost of its whole shares.
        CHECK(proportional(issued,upper,supply,true,&invested));
    }
    else { supply=upper; issued=amount; } // Sponsor preexisting unowned SOL without gifting it to the next wallet.
    REQUIRE(issued>=minimum && issued<=UINT64_MAX-supply,BAD_QUOTE);
    CHECK(create_lot(s,nonce,issued,amount,gen));
    CHECK(transfer_in(user,r,amount));
    REQUIRE(invested<=amount,BAD_QUOTE);
    uint64_t change=amount-invested;
    if(change) {
        CHECK(send_lamports(r,s->ka+2,change));
        put(s->ka+2,L_CREDIT,change);
    }
    put(r,R_SUPPLY,supply+issued); put(r,R_NONCE,nonce+1); put(r,R_GENERATION,gen);
    return SUCCESS;
}
static uint64_t retire_lot(const SolAccountInfo *lot,const SolAccountInfo *user) {
    REQUIRE(val(lot,L_CREDIT)==0,BAD_STATE);
    sol_memset(lot->data,0,LOT_LEN); // Prevent reusing a closed receipt within the same transaction.
    return send_lamports(lot,user,*lot->lamports);
}
static uint64_t withdraw_lp(const SolParameters *s) {
    bool close_only=s->data[0]==13;
    REQUIRE(s->ka_num==3 && s->data_len==(close_only?9:25),BAD_INSTRUCTION);
    CHECK(public_reserve(s));
    const SolAccountInfo *user=s->ka,*r=s->ka+1,*lot=s->ka+2;
    REQUIRE(program_account(lot,s->program_id,LOT_LEN,LOT_TAG) && lot->is_writable &&
            has_key(lot,L_RESERVE,r) && has_key(lot,L_WALLET,user) && val(lot,L_NONCE)==read_u64(s->data+1),BAD_ACCOUNT);
    uint8_t bump;
    SolSignerSeed seeds[]={{LOT_SEED,sizeof(LOT_SEED)-1},{r->key->x,32},{user->key->x,32},{s->data+1,8},{&bump,1}};
    CHECK(check_pda(lot,s->program_id,seeds,4,&bump));
    uint64_t shares=val(lot,L_SHARES),supply=val(r,R_SUPPLY),locked=val(r,R_LOCKED),cash;
    CHECK(liquid_cash(r,&cash));
#ifdef DEFERRED_PROFIT_RELEASE
    // Old lots redeem only the legacy equity set aside at activation.
    if(HAS_CLAIMS_LAYOUT(r)) {
        REQUIRE(cash>=val(r,R_LEGACY_CASH),BAD_STATE);
        cash=val(r,R_LEGACY_CASH); locked=0;
    }
#endif
    const bool current=val(lot,L_GENERATION)==val(r,R_GENERATION);
    const uint64_t credit=val(lot,L_CREDIT);
    REQUIRE((!current || shares<=supply) && credit<=*lot->lamports,BAD_STATE);
    if(close_only) {
        REQUIRE(credit==0 && (!current || shares==0 || (cash==0 && locked==0)),BAD_STATE);
        if(current) put(r,R_SUPPLY,supply-shares);
        return retire_lot(lot,user);
    }
    const uint64_t amount=read_u64(s->data+9),max_burn=read_u64(s->data+17);
    const uint64_t basis=val(lot,L_BASIS),deposited=val(lot,L_TIME);
    uint64_t now;
    CHECK(lp_clock(&now));
    REQUIRE(amount,BAD_AMOUNT);
    REQUIRE(now>=deposited && (amount<=basis || now-deposited>=3600),BAD_TIME);
    // Rounding change is real SOL held by the lot. It survives a reserve loss
    // and is paid first, subject to the same basis and timestamp as share value.
    const uint64_t from_credit=amount<credit?amount:credit;
    const uint64_t from_pool=amount-from_credit;
    uint64_t burn=0, redeemed=0;
    if(from_pool) {
        REQUIRE(current && shares && from_pool<=cash,BAD_AMOUNT);
        // Pending trades can consume the reserve's entire stake. Cash is its
        // equity floor. Keep the last unit of ownership until settlement.
        CHECK(proportional(from_pool,supply,cash,true,&burn));
        REQUIRE(burn<=shares && burn<=max_burn && (burn<supply || locked==0),BAD_QUOTE);
        CHECK(proportional(burn,cash,supply,false,&redeemed));
        REQUIRE(redeemed>=from_pool,BAD_QUOTE);
        CHECK(send_lamports(r,lot,redeemed));
#ifdef DEFERRED_PROFIT_RELEASE
        if(HAS_CLAIMS_LAYOUT(r)) put(r,R_LEGACY_CASH,cash-redeemed);
#endif
        put(r,R_SUPPLY,supply-burn);
    }
    const uint64_t left_shares=current?shares-burn:0;
    // If any pool value was needed, all previous credit has been used. Thus
    // at least one summand is always zero and this addition cannot overflow.
    const uint64_t left_credit=(credit-from_credit)+(redeemed-from_pool);
    put(lot,L_SHARES,left_shares); put(lot,L_CREDIT,left_credit);
    put(lot,L_BASIS,basis>amount?basis-amount:0);
    CHECK(send_lamports(lot,user,amount));
    if(left_shares==0 && left_credit==0) return retire_lot(lot,user);
    return SUCCESS;
}

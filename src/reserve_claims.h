// The v3 reserve exposes three separately accounted balances: older share
// holders' equity, new refundable principal, and earned or contributed surplus.
static uint64_t check_lot_address(const SolParameters *s,const SolAccountInfo *r,const SolAccountInfo *wallet,
                                  const SolAccountInfo *lot,const uint8_t *nonce) {
    uint8_t bump;
    SolSignerSeed seeds[]={{LOT_SEED,sizeof(LOT_SEED)-1},{r->key->x,32},{wallet->key->x,32},{nonce,8}};
    return check_pda(lot,s->program_id,seeds,4,&bump);
}

static uint64_t activate_claims(const SolParameters *s) {
    REQUIRE(s->ka_num==4 && s->data_len==1,BAD_INSTRUCTION);
    const SolAccountInfo *owner=s->ka,*r=s->ka+1,*founder=s->ka+2;
    CHECK(reserve_ok(r,s->program_id));
#ifdef TRADER_FUNDED_RELEASE
    const bool direct=s->data[0]==19;
    const bool previous=r->data_len==CLAIMS_RESERVE_LEN && !trader_funded(r);
    REQUIRE(r->is_writable && founder->is_writable && (r->data_len==LP_RESERVE_LEN || (direct && previous)),BAD_STATE);
#else
    REQUIRE(r->is_writable && founder->is_writable && r->data_len==LP_RESERVE_LEN,BAD_STATE);
#endif
    REQUIRE(wallet_signer(owner) && has_key(r,R_ADMIN,owner) && system_program(s->ka+3),BAD_SIGNER);
    REQUIRE(val(r,R_COUNT)==0 && val(r,R_LOCKED)==0,BAD_STATE);
    CHECK(check_lot_address(s,r,owner,founder,ZERO));
#ifdef TRADER_FUNDED_RELEASE
    if(previous) {
        // The account size and all outstanding claims/receipts stay valid.
        sol_memcpy(r->data,UNMATCHED_TAG,8);
        return SUCCESS;
    }
#endif
    const uint64_t old_rent=val(r,R_RENT),supply=val(r,R_SUPPLY);
    uint64_t new_rent;
    CHECK(account_rent(r,R_RENT,CLAIMS_RESERVE_LEN,&new_rent));
    REQUIRE(*r->lamports>=old_rent,BAD_RENT);
    const uint64_t cash=*r->lamports-old_rent;
    const bool convert=supply && cash && program_account(founder,s->program_id,LOT_LEN,LOT_TAG) &&
        has_key(founder,L_RESERVE,r) && has_key(founder,L_WALLET,owner) && val(founder,L_NONCE)==0 &&
        val(founder,L_GENERATION)==val(r,R_GENERATION) && val(founder,L_SHARES)==supply &&
        val(founder,L_BASIS)==cash && val(founder,L_CREDIT)==0;
    if(convert) {
        // The owner signs for this receipt. Conversion applies only to their
        // sole, at-basis holding and never changes another holder's receipt.
        sol_memcpy(founder->data,FIXED_TAG,8);
        put(founder,L_SHARES,cash);
    }
    CHECK(transfer_in(owner,r,new_rent-old_rent));
    write_u64(r->data-sizeof(uint64_t),CLAIMS_RESERVE_LEN);
#ifdef TRADER_FUNDED_RELEASE
    sol_memcpy(r->data,direct?UNMATCHED_TAG:CLAIMS_TAG,8); put(r,R_RENT,new_rent);
#else
    sol_memcpy(r->data,CLAIMS_TAG,8); put(r,R_RENT,new_rent);
#endif
    put(r,R_PRINCIPAL,convert?cash:0); put(r,R_OWED,0);
    put(r,R_LEGACY_CASH,!convert && supply?cash:0);
    if(convert) put(r,R_SUPPLY,0);
    return SUCCESS;
}

static uint64_t deposit_fixed(const SolParameters *s) {
    REQUIRE(s->ka_num==4 && s->data_len==25 && system_program(s->ka+3),BAD_INSTRUCTION);
    CHECK(public_reserve(s));
    const SolAccountInfo *user=s->ka,*r=s->ka+1,*lot=s->ka+2;
    REQUIRE(HAS_CLAIMS_LAYOUT(r),BAD_STATE);
    const uint64_t nonce=read_u64(s->data+1),amount=read_u64(s->data+9),minimum=read_u64(s->data+17);
    REQUIRE(nonce==val(r,R_NONCE) && nonce<UINT64_MAX && amount && minimum && amount>=minimum,BAD_AMOUNT);
    REQUIRE(val(r,R_PRINCIPAL)<=UINT64_MAX-amount,BAD_AMOUNT);
    CHECK(create_lot(s,nonce,amount,amount,val(r,R_GENERATION)));
    CHECK(transfer_in(user,r,amount));
    sol_memcpy(lot->data,FIXED_TAG,8);
    put(r,R_NONCE,nonce+1); put(r,R_PRINCIPAL,val(r,R_PRINCIPAL)+amount);
    return SUCCESS;
}

static uint64_t withdraw_fixed(const SolParameters *s) {
    REQUIRE(s->ka_num==3 && s->data_len==25,BAD_INSTRUCTION);
    CHECK(public_reserve(s));
    const SolAccountInfo *user=s->ka,*r=s->ka+1,*lot=s->ka+2;
    REQUIRE(HAS_CLAIMS_LAYOUT(r),BAD_STATE);
    REQUIRE(lot->is_writable && program_account(lot,s->program_id,LOT_LEN,FIXED_TAG) &&
            has_key(lot,L_RESERVE,r) && has_key(lot,L_WALLET,user) &&
            val(lot,L_NONCE)==read_u64(s->data+1),BAD_ACCOUNT);
    CHECK(check_lot_address(s,r,user,lot,s->data+1));
    const uint64_t amount=read_u64(s->data+9),basis=val(lot,L_BASIS);
    REQUIRE(amount && amount<=basis && amount<=read_u64(s->data+17) && basis==val(lot,L_SHARES) &&
            amount<=val(r,R_PRINCIPAL),BAD_AMOUNT);
    uint64_t cash;
    CHECK(tradable_cash(r,&cash));
    REQUIRE(amount<=cash,RESERVE_DEPLETED);
    CHECK(send_lamports(r,user,amount));
    put(r,R_PRINCIPAL,val(r,R_PRINCIPAL)-amount);
    put(lot,L_SHARES,basis-amount); put(lot,L_BASIS,basis-amount);
    if(amount==basis) return retire_lot(lot,user);
    return SUCCESS;
}

static uint64_t pay_profit(const SolParameters *s) {
    REQUIRE(s->ka_num==6 && s->data_len==25,BAD_INSTRUCTION);
    const SolAccountInfo *payer=s->ka,*r=s->ka+1,*market=s->ka+2;
    const SolAccountInfo *claim=s->ka+3,*trader=s->ka+4;
    REQUIRE(wallet_signer(payer) && system_program(s->ka+5),BAD_SIGNER);
    CHECK(market_identity(market,r,s->program_id));
    REQUIRE(r->is_writable && r->data_len==CLAIMS_RESERVE_LEN && claim->is_writable &&
            trader->is_writable && !trader->executable,BAD_ACCOUNT);
    REQUIRE(program_account(claim,s->program_id,POSITION_LEN,DEBT_TAG) && claim->data[P_STATE]==PROFIT_OWED &&
            has_key(claim,P_MARKET,market) && has_key(claim,P_USER,trader) &&
            val(claim,P_NONCE)==read_u64(s->data+1),BAD_ACCOUNT);
    SolSignerSeed seeds[]={{POS_SEED,8},{market->key->x,32},{trader->key->x,32},{s->data+1,8}};
    uint8_t bump;
    CHECK(check_pda(claim,s->program_id,seeds,4,&bump));
    const uint64_t owed=val(claim,P_TARGET),surplus=read_u64(s->data+17);
    REQUIRE(owed && read_u64(s->data+9)==owed && surplus<=owed && owed<=val(r,R_OWED),BAD_AMOUNT);
    const uint64_t personal=owed-surplus;
    REQUIRE(!personal || has_key(r,R_ADMIN,payer),BAD_SIGNER);
    if(surplus) {
        uint64_t cash;
        CHECK(tradable_cash(r,&cash));
        uint64_t principal=val(r,R_PRINCIPAL);
        REQUIRE(cash>=principal && surplus<=cash-principal,RESERVE_DEPLETED);
    }
    // Paying one's own claim requires its payee's owner signature. There is
    // no reason to transfer SOL from that wallet to itself.
    if(personal && !key_matches(payer->key,trader->key->x)) CHECK(transfer_in(payer,trader,personal));
    // The system transfer must see the original account balances. Its CPI
    // does not include the reserve account used for the separate surplus leg.
    if(surplus) CHECK(send_lamports(r,trader,surplus));
    put(r,R_OWED,val(r,R_OWED)-owed);
    sol_memset(claim->data,0,POSITION_LEN);
    return send_lamports(claim,trader,*claim->lamports);
}

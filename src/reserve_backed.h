static uint64_t activate_backed(const SolParameters *s) {
    REQUIRE(s->ka_num==3 && s->data_len==1 && system_program(s->ka+2),BAD_INSTRUCTION);
    const SolAccountInfo *owner=s->ka,*r=s->ka+1;
    CHECK(reserve_ok(r,s->program_id));
    REQUIRE(wallet_signer(owner) && has_key(r,R_ORIGIN,owner) && has_key(r,R_ADMIN,owner),BAD_SIGNER);
    REQUIRE(r->is_writable && trader_funded(r) && val(r,R_COUNT)==0 &&
            val(r,R_LOCKED)==0 && val(r,R_OWED)==0,BAD_STATE);
    uint64_t cash,rent;
    CHECK(tradable_cash(r,&cash));
    REQUIRE(cash>=val(r,R_PRINCIPAL),RESERVE_DEPLETED);
    CHECK(account_rent(r,R_RENT,BACKED_LEN,&rent));
    CHECK(transfer_in(owner,r,rent-val(r,R_RENT)));
    write_u64(r->data-sizeof(uint64_t),BACKED_LEN);
    sol_memcpy(r->data,BACKED_TAG,8);
    put(r,R_RENT,rent);put(r,R_SPONSOR_FREE,0);
    return SUCCESS;
}

static uint64_t sponsor_capital(const SolParameters *s) {
    const bool deposit=s->data[0]==DEPOSIT_SPONSOR;
    REQUIRE(s->data_len==9 && s->ka_num==(deposit?3:2),BAD_INSTRUCTION);
    const SolAccountInfo *owner=s->ka,*r=s->ka+1;
    CHECK(reserve_ok(r,s->program_id));
    REQUIRE(wallet_signer(owner) && has_key(r,R_ORIGIN,owner),BAD_SIGNER);
    REQUIRE(backed(r) && r->is_writable,BAD_STATE);
    const uint64_t amount=read_u64(s->data+1),free=val(r,R_SPONSOR_FREE);
    REQUIRE(amount,BAD_AMOUNT);
    if(deposit) {
        REQUIRE(system_program(s->ka+2) && free<=UINT64_MAX-amount,BAD_AMOUNT);
        CHECK(transfer_in(owner,r,amount));
        put(r,R_SPONSOR_FREE,free+amount);
    } else {
        uint64_t cash;
        CHECK(tradable_cash(r,&cash));
        REQUIRE(amount<=free && cash>=val(r,R_PRINCIPAL) && free<=cash-val(r,R_PRINCIPAL),RESERVE_DEPLETED);
        CHECK(send_lamports(r,owner,amount));
        put(r,R_SPONSOR_FREE,free-amount);
    }
    return SUCCESS;
}

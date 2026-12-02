// Layout is independent of the existing 672-byte vault state so old holders
// can redeem with the original account list, including while trades are paused.
enum { POLICY_REVIEWER=40, POLICY_MAX_BUY=72, POLICY_BUY_CEILING=80,
       POLICY_SPENT=88, POLICY_BUY_BPS=96, POLICY_SELL_BPS=98,
       POLICY_PAUSED=100, POLICY_LEN=101 };
static const uint8_t POLICY_TAG[]="TVPOL001", POLICY_SEED[]="mirror-policy";
enum { ASSET_SCALE=72, ASSET_FLOOR=80, ASSET_CEILING=88, ASSET_EXPIRY=96,
       ASSET_SELL_LIMIT=104, ASSET_SOLD=112, ASSET_POLICY_LEN=120 };
static const uint8_t ASSET_TAG[]="TVASSET1", ASSET_SEED[]="mirror-asset";

// Register an expiring band in raw USDC per SCALE raw units of the named mint.
// A separate lifetime sell allowance is denominated in that asset's raw units.
static uint64_t set_asset_policy(const SolParameters *p) {
    SolAccountInfo *a=p->ka,*state=a+1,*asset=a+2;
    REQUIRE(p->ka_num==5 && p->data_len==41 && system_program(a+4),BAD_INSTRUCTION);
    REQUIRE(wallet_signer(a) && key_matches(a->key,state->data+MANAGER) && asset->is_writable,BAD_SIGNER);
    REQUIRE(supported_token(a+3,true) && a[3].data[45]==1 && !key_matches(a[3].key,USDC) &&
            !key_matches(a[3].key,state->data+SHARE_MINT),BAD_ACCOUNT);
    REQUIRE(read_u64(p->data+1)>0 && read_u64(p->data+9)>0 &&
            read_u64(p->data+17)>=read_u64(p->data+9),BAD_QUOTE);
    uint8_t bump;
    SolSignerSeed seeds[]={{ASSET_SEED,sizeof(ASSET_SEED)-1},{state->key->x,32},{a[3].key->x,32},{&bump,1}};
    CHECK(check_pda(asset,p->program_id,seeds,3,&bump));
    if(!program_account(asset,p->program_id,ASSET_POLICY_LEN,ASSET_TAG)) {
        uint64_t rent;CHECK(minimum_balance(ASSET_POLICY_LEN,&rent));
        CHECK(initialize_pda(a,asset,p->program_id,seeds,4,ASSET_POLICY_LEN,rent));
        sol_memcpy(asset->data,ASSET_TAG,8);sol_memcpy(asset->data+8,state->key->x,32);
        sol_memcpy(asset->data+40,a[3].key->x,32);
    }
    REQUIRE(key_matches(state->key,asset->data+8) && key_matches(a[3].key,asset->data+40),BAD_STATE);
    sol_memcpy(asset->data+ASSET_SCALE,p->data+1,40);
    return SUCCESS;
}

static uint64_t verified_asset(const SolParameters *p,const SolAccountInfo *asset,const uint8_t *mint,uint64_t slot) {
    REQUIRE(program_account(asset,p->program_id,ASSET_POLICY_LEN,ASSET_TAG) &&
            key_matches(p->ka[1].key,asset->data+8) && sol_memcmp(asset->data+40,mint,32)==0,BAD_ACCOUNT);
    REQUIRE(slot<=read_u64(asset->data+ASSET_EXPIRY),BAD_TIME);
    return SUCCESS;
}

static uint64_t bounded_asset_value(const SolAccountInfo *asset,uint64_t units,bool upper,uint64_t *value) {
    return proportional(units,read_u64(asset->data+(upper?ASSET_CEILING:ASSET_FLOOR)),
                        read_u64(asset->data+ASSET_SCALE),!upper,value);
}

static uint64_t charge_asset_trade(const SolAccountInfo *asset,bool buy,uint64_t pay,uint64_t receive) {
    uint64_t bound;
    CHECK(bounded_asset_value(asset,buy?receive:pay,buy,&bound));
    REQUIRE(buy?pay<=bound:receive>=bound,BAD_QUOTE);
    if(!buy) {
        uint64_t sold=read_u64(asset->data+ASSET_SOLD),limit=read_u64(asset->data+ASSET_SELL_LIMIT);
        REQUIRE(asset->is_writable && sold<=limit && pay<=limit-sold,BAD_AMOUNT);
        write_u64(asset->data+ASSET_SOLD,sold+pay);
    }
    return SUCCESS;
}

// Owner sets the distinct transaction reviewer, maximum USDC per buy, lifetime
// gross USDC ceiling, buy/sell fractions of custody, and the pause switch.
// Reconfiguring a policy never clears recorded spending.
static uint64_t set_mirror_policy(const SolParameters *p) {
    SolAccountInfo *a=p->ka,*state=a+1,*policy=a+2;
    REQUIRE(p->ka_num==4 && p->data_len==54 && system_program(a+3),BAD_INSTRUCTION);
    REQUIRE(wallet_signer(a) && key_matches(a->key,state->data+MANAGER) && policy->is_writable,BAD_SIGNER);
    const uint8_t *reviewer=p->data+1;
    REQUIRE(!key_matches(&SYSTEM_ID,reviewer) && !key_matches(a->key,reviewer) &&
            sol_memcmp(reviewer,state->data+MIRROR_SIGNER,32)!=0,BAD_SIGNER);
    REQUIRE(u16(p->data+49)<=10000 && u16(p->data+51)<=10000 && p->data[53]<=1,BAD_AMOUNT);
    uint8_t bump;
    SolSignerSeed seeds[]={{POLICY_SEED,sizeof(POLICY_SEED)-1},{state->key->x,32},{&bump,1}};
    CHECK(check_pda(policy,p->program_id,seeds,2,&bump));
    if(!program_account(policy,p->program_id,POLICY_LEN,POLICY_TAG)) {
        uint64_t rent;CHECK(minimum_balance(POLICY_LEN,&rent));
        CHECK(initialize_pda(a,policy,p->program_id,seeds,3,POLICY_LEN,rent));
        sol_memcpy(policy->data,POLICY_TAG,8);sol_memcpy(policy->data+8,state->key->x,32);
    }
    REQUIRE(key_matches(state->key,policy->data+8),BAD_STATE);
    sol_memcpy(policy->data+POLICY_REVIEWER,reviewer,48);
    sol_memcpy(policy->data+POLICY_BUY_BPS,p->data+49,5);
    return SUCCESS;
}

static uint64_t verify_mirror_policy(const SolParameters *p,unsigned index,const SolAccountInfo *counterparty) {
    const SolAccountInfo *s=p->ka+1,*policy=p->ka+index,*reviewer=policy+1;
    REQUIRE(program_account(policy,p->program_id,POLICY_LEN,POLICY_TAG) &&
            key_matches(s->key,policy->data+8) && !policy->data[POLICY_PAUSED],BAD_STATE);
    REQUIRE(sol_memcmp(s->data+MANAGER,s->data+MIRROR_SIGNER,32)!=0,BAD_SIGNER);
    REQUIRE(reviewer->is_signer && key_matches(reviewer->key,policy->data+POLICY_REVIEWER) &&
            !key_matches(reviewer->key,s->data+MIRROR_SIGNER) && !key_matches(reviewer->key,counterparty->key->x),BAD_SIGNER);
    return SUCCESS;
}

static uint64_t charge_mirror_policy(SolAccountInfo *policy,bool buy,uint64_t pay,uint64_t available) {
    uint64_t fraction;
    unsigned bps=u16(policy->data+(buy?POLICY_BUY_BPS:POLICY_SELL_BPS));
    CHECK(proportional(available,bps,10000,false,&fraction));
    if(!buy && bps && available && !fraction)fraction=1;
    REQUIRE(pay<=fraction,BAD_AMOUNT);
    if(buy) {
        uint64_t spent=read_u64(policy->data+POLICY_SPENT),ceiling=read_u64(policy->data+POLICY_BUY_CEILING);
        REQUIRE(policy->is_writable && pay<=read_u64(policy->data+POLICY_MAX_BUY) &&
                spent<=ceiling && pay<=ceiling-spent,BAD_AMOUNT);
        write_u64(policy->data+POLICY_SPENT,spent+pay);
    }
    return SUCCESS;
}

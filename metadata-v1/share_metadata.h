#ifndef TRENCHV_SHARE_METADATA_H
#define TRENCHV_SHARE_METADATA_H

// Candidate-only extension, included after the program has defined TOKEN.
static const SolPubkey METAPLEX = {{11,112,101,177,227,209,124,69,56,157,82,127,107,4,195,205,88,184,108,115,26,160,253,181,73,182,209,188,3,248,41,70}};
static const SolPubkey BRAND_MANAGER = {{105,174,73,113,27,31,19,31,229,220,59,160,47,109,57,94,170,247,215,132,237,245,61,178,142,126,184,186,233,69,24,75}};
static const uint8_t METADATA_SEED[] = "metadata";
static const uint8_t URI_PREFIX[] = "https://trenchv.xyz/api/token-metadata/";
static const uint8_t BASE58[] = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz";

typedef struct {
    uint8_t mint[32];
    bool basket;
    char name[33];
    char symbol[11];
} ShareName;
static const ShareName OFFICIAL_NAMES[] = {
#include "generated_share_names.inc"
};

// Verify the mint's canonical base58 text before embedding it in the HTTPS URI.
static bool mint_text_matches(const SolPubkey *mint, const uint8_t *text, unsigned length) {
    unsigned zero_bytes = 0, ones = 0;
    while (zero_bytes < 32 && mint->x[zero_bytes] == 0) zero_bytes++;
    while (ones < length && text[ones] == '1') ones++;
    if (ones != zero_bytes) return false;
    uint32_t words[8] = {0};
    for (unsigned i = ones; i < length; i++) {
        unsigned digit = 0;
        while (digit < 58 && BASE58[digit] != text[i]) digit++;
        if (digit == 58) return false;
        uint64_t carry = digit;
        for (unsigned j = 0; j < 8; j++) {
            carry += (uint64_t)words[j] * 58;
            words[j] = (uint32_t)carry;
            carry >>= 32;
        }
        if (carry) return false;
    }
    for (unsigned i = 0; i < 32; i++)
        if (mint->x[31-i] != (uint8_t)(words[i/4] >> (8*(i%4)))) return false;
    return true;
}

static unsigned write_string(uint8_t *out, const char *value, unsigned length) {
    out[0] = length;
    out[1] = 0; out[2] = 0; out[3] = 0;
    sol_memcpy(out+4, value, length);
    return length+4;
}

static unsigned bounded_length(const char *value, unsigned max) {
    unsigned i = 0;
    while (i < max && value[i]) i++;
    return i;
}

static uint64_t publish_share_metadata(const SolParameters *p, const uint8_t *expected_mint,
                                       bool basket, const SolSignerSeeds *signer) {
    REQUIRE(p->ka_num == 7 && p->data_len >= 33 && p->data_len <= 45, BAD_INSTRUCTION);
    const SolAccountInfo *a = p->ka, *state = a+1, *mint = a+2, *metadata = a+3;
    REQUIRE(wallet_signer(a) && system_program(a+5) && a[6].executable &&
            key_matches(a[6].key, METAPLEX.x) && key_matches(a[4].key, BRAND_MANAGER.x), BAD_ACCOUNT);
    REQUIRE(key_matches(mint->key,expected_mint) && key_matches(mint->owner,TOKEN.x) && !mint->executable &&
            mint->data_len == 82 && mint->data[0] == 1 && !mint->data[1] && !mint->data[2] && !mint->data[3] &&
            key_matches(state->key,mint->data+4) && mint->data[44] == 6 && mint->data[45] == 1, BAD_ACCOUNT);
    unsigned address_len = (unsigned)p->data_len-1;
    const uint8_t *address_text = p->data+1;
    REQUIRE(mint_text_matches(mint->key,address_text,address_len), BAD_ACCOUNT);
    SolSignerSeed metadata_seeds[] = {{METADATA_SEED,sizeof(METADATA_SEED)-1},{METAPLEX.x,32},{mint->key->x,32}};
    uint8_t ignored;
    CHECK(check_pda(metadata,&METAPLEX,metadata_seeds,3,&ignored));
    if (key_matches(metadata->owner,METAPLEX.x)) {
        // Keep checkout retries idempotent even after the manager updates a label.
        REQUIRE(!metadata->executable && metadata->data_len >= 65 && metadata->data[0] == 4 &&
                key_matches(mint->key,metadata->data+33), BAD_ACCOUNT);
        return SUCCESS;
    }
    REQUIRE(metadata->is_writable && system_account(metadata), BAD_ACCOUNT);
    char fallback_name[24], fallback_symbol[10];
    const char *title = basket ? "TrenchV Basket " : "TrenchV Share ";
    unsigned prefix_len = basket ? 15 : 14;
    sol_memcpy(fallback_name,title,prefix_len);
    sol_memcpy(fallback_name+prefix_len,address_text+address_len-8,8);
    sol_memcpy(fallback_symbol,basket ? "TVB" : "TVS",3);
    sol_memcpy(fallback_symbol+3,address_text+address_len-6,6);
    const char *name = fallback_name, *symbol = fallback_symbol;
    unsigned name_len = prefix_len+8, symbol_len = 9;
    for (unsigned i = 0; i < SOL_ARRAY_SIZE(OFFICIAL_NAMES); i++) {
        const ShareName *known = OFFICIAL_NAMES+i;
        if (known->basket == basket && key_matches(mint->key,known->mint)) {
            name=known->name; symbol=known->symbol;
            name_len=bounded_length(name,32); symbol_len=bounded_length(symbol,10);
            break;
        }
    }
    // Metaplex CreateMetadataAccountV3: DataV2 + is_mutable + optional collection details.
    uint8_t bytes[180];
    bytes[0] = 33;
    unsigned offset = 1;
    offset += write_string(bytes+offset,name,name_len);
    offset += write_string(bytes+offset,symbol,symbol_len);
    unsigned uri_len = sizeof(URI_PREFIX)-1+address_len;
    bytes[offset] = (uint8_t)uri_len;
    bytes[offset+1] = 0; bytes[offset+2] = 0; bytes[offset+3] = 0;
    offset += 4;
    sol_memcpy(bytes+offset,URI_PREFIX,sizeof(URI_PREFIX)-1);
    offset += sizeof(URI_PREFIX)-1;
    sol_memcpy(bytes+offset,address_text,address_len);
    offset += address_len;
    // Zero royalty, no creators, collection, or uses. The fixed manager can
    // refine the label later. No collection details.
    const uint8_t flags[] = {0,0,0,0,0,1,0};
    sol_memcpy(bytes+offset,flags,sizeof(flags));
    offset += sizeof(flags);
    SolAccountMeta metas[] = {{metadata->key,true,false},{mint->key,false,false},{state->key,false,true},
                              {a[0].key,true,true},{a[4].key,false,false},{a[5].key,false,false}};
    SolInstruction ix = {(SolPubkey*)&METAPLEX,metas,6,bytes,offset};
    return sol_invoke_signed(&ix,a,7,signer,1);
}
#endif

#ifndef PUMP_SBF_COMMON_H
#define PUMP_SBF_COMMON_H
#include <solana_sdk.h>

#define REQUIRE(condition, error) do { if (!(condition)) return (error); } while (0)
#define CHECK(result) do { uint64_t code = (result); if (code != SUCCESS) return code; } while (0)

enum {
    BAD_INSTRUCTION = 1, BAD_ACCOUNT = 2, BAD_SIGNER = 3, BAD_STATE = 4,
    BAD_QUOTE = 5, BAD_TIME = 6, BAD_AMOUNT = 7, BAD_RENT = 8, RESERVE_DEPLETED = 9
};
static const SolPubkey SYSTEM_ID = {{0}};
// Runtime ABI fields for the two sysvars used by the program.
typedef struct {
    uint64_t slot;
    int64_t epoch_start_timestamp;
    uint64_t epoch;
    uint64_t leader_schedule_epoch;
    int64_t unix_timestamp;
} Clock;
typedef struct {
    uint64_t lamports_per_byte_year;
    uint64_t exemption_threshold_bits;
    uint64_t reserved;
} Rent;
extern uint64_t sol_get_clock_sysvar(Clock *clock);
extern uint64_t sol_get_rent_sysvar(Rent *rent);

// The compiler uses this for aggregate copies when no C runtime is linked.
void *memcpy(void *destination, const void *source, size_t length) {
    volatile uint8_t *to = destination;
    const volatile uint8_t *from = source;
    for (size_t i = 0; i < length; i++) to[i] = from[i];
    return destination;
}

static uint64_t read_u64(const uint8_t *bytes) {
    uint64_t value = 0;
    for (int i = 0; i < 8; i++) value |= ((uint64_t)bytes[i]) << (i * 8);
    return value;
}

static void write_u64(uint8_t *bytes, uint64_t value) {
    for (int i = 0; i < 8; i++) bytes[i] = (uint8_t)(value >> (i * 8));
}

static bool key_matches(const SolPubkey *key, const uint8_t *bytes) {
    return sol_memcmp(key->x, bytes, SIZE_PUBKEY) == 0;
}

static bool system_account(const SolAccountInfo *account) {
    return key_matches(account->owner, SYSTEM_ID.x) && !account->executable && account->data_len == 0;
}

static bool wallet_signer(const SolAccountInfo *account) {
    return system_account(account) && account->is_signer && account->is_writable;
}

static bool system_program(const SolAccountInfo *account) {
    return key_matches(account->key, SYSTEM_ID.x) && account->executable;
}

static bool program_account(const SolAccountInfo *account, const SolPubkey *program,
                            uint64_t size, const uint8_t *version) {
    return key_matches(account->owner, program->x) && !account->executable &&
           account->data_len == size && sol_memcmp(account->data, version, 8) == 0;
}

static uint64_t minimum_balance(uint64_t size, uint64_t *balance) {
    Rent rent;
    CHECK(sol_get_rent_sysvar(&rent));
    // Exact integer calculation for rent exemption multipliers 1.0 and 2.0.
    uint64_t multiplier = 0;
    if (rent.exemption_threshold_bits == 0x3ff0000000000000ULL) multiplier = 1;
    if (rent.exemption_threshold_bits == 0x4000000000000000ULL) multiplier = 2;
    REQUIRE(multiplier != 0 && rent.lamports_per_byte_year != 0, BAD_RENT);
    const uint64_t bytes = (size + 128) * multiplier;
    REQUIRE(rent.lamports_per_byte_year <= 1000000000, BAD_RENT);
    *balance = bytes * rent.lamports_per_byte_year;
    return SUCCESS;
}

static uint64_t transfer_in(const SolAccountInfo *payer, const SolAccountInfo *vault, uint64_t amount) {
    if (amount == 0) return SUCCESS;
    uint8_t data[12] = {2}; // SystemInstruction::Transfer
    write_u64(data + 4, amount);
    SolAccountMeta metas[] = {{payer->key, true, true}, {vault->key, true, false}};
    SolInstruction ix = { (SolPubkey *)&SYSTEM_ID, metas, 2, data, sizeof(data) };
    const SolAccountInfo accounts[] = {*payer, *vault};
    return sol_invoke(&ix, accounts, SOL_ARRAY_SIZE(accounts));
}

static uint64_t initialize_pda(const SolAccountInfo *payer, const SolAccountInfo *pda,
                               const SolPubkey *program, SolSignerSeed *seeds, int count,
                               uint64_t space, uint64_t balance) {
    REQUIRE(system_account(pda) && pda->is_writable, BAD_ACCOUNT);
    const uint64_t present = *pda->lamports;
    if (present < balance) CHECK(transfer_in(payer, pda, balance - present));

    // Allocate then assign so a pre-funded PDA is still usable.
    SolAccountMeta meta = {pda->key, true, true};
    const SolSignerSeeds signer = {seeds, count};
    uint8_t allocate[12] = {8}; // SystemInstruction::Allocate
    write_u64(allocate + 4, space);
    SolInstruction ix = {(SolPubkey *)&SYSTEM_ID, &meta, 1, allocate, sizeof(allocate)};
    CHECK(sol_invoke_signed(&ix, pda, 1, &signer, 1));
    SolAccountInfo expanded = *pda;
    expanded.data_len = space;
    uint8_t assign[36] = {1}; // SystemInstruction::Assign
    sol_memcpy(assign + 4, program->x, SIZE_PUBKEY);
    ix.data = assign;
    ix.data_len = sizeof(assign);
    return sol_invoke_signed(&ix, &expanded, 1, &signer, 1);
}

static uint64_t check_pda(const SolAccountInfo *account, const SolPubkey *program,
                          SolSignerSeed *seeds, int count, uint8_t *bump) {
    SolPubkey expected;
    CHECK(sol_try_find_program_address(seeds, count, program, &expected, bump));
    REQUIRE(key_matches(account->key, expected.x), BAD_ACCOUNT);
    return SUCCESS;
}

#endif

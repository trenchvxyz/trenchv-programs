"""Execute signed local positions against the exact proposed 2× release."""
from litesvm_leverage import BINARY, PRICE, SOL, MAX_PRICE, Pool, full_trader_funded_order, scenario

DOUBLE = BINARY.parent / "open_market_double.so"


def run():
    for mode in ("immediate", "deferred", "trader"):
        for side in (1, 2):
            for entry, exit_price in ((100 * PRICE, 110 * PRICE), (100 * PRICE, 90 * PRICE),
                                      (100 * PRICE, 150 * PRICE), (100 * PRICE, 20 * PRICE),
                                      (MAX_PRICE, MAX_PRICE // 2 + 1), (1, MAX_PRICE), (7, 9)):
                scenario(mode, side, entry, exit_price, release=DOUBLE, multiple=2, amount=SOL-1)
            for path in ("refund", "outage", "fallback"):
                scenario(mode, side, 100 * PRICE, 110 * PRICE, release=DOUBLE, multiple=2, path=path)
            # Pending orders written by the deployed 3× binary resolve under their original terms.
            for legacy in (True, False):
                scenario(mode, side, 100 * PRICE, 110 * PRICE, release=DOUBLE, prior_binary=BINARY, legacy=legacy)
    for side in (1, 2):
        full_trader_funded_order(side, release=DOUBLE, multiple=2, second_market=side==2)
    old = Pool(BINARY.read_bytes(), SOL)
    old.publish(140, 100)
    old.send(old.open(23, 0, 2), old.trader, reject=1)
    assert old.closed(old.pos(0))
    print("Native 2× entry, signed exits, caps, odd-lamport stakes, prior 1×/3× orders and five-SOL batches passed.")


if __name__ == "__main__":
    run()

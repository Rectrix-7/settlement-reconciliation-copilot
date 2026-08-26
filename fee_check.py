"""
Fee integrity checker — Day 2, Part 2a.

Pure deterministic recomputation, no LLM. This is the piece that catches
the forex-markup case the ID/amount matcher can't: it doesn't matter that
a settlement batch "ties out" against its own bank credit if the batch's
own net_amount already has an undisclosed deduction baked into it. The
only way to catch that is to independently recompute what the fee SHOULD
be from first principles (gross_amount + payment_method) and compare.

This mirrors a real merchant complaint: an 8% forex/currency-conversion
fee applied without being itemized as a labeled line. A merchant manually
recomputing fees is exactly the tedious, error-prone task this should
replace.

Output: fee_check_results.csv — one row per transaction with
  expected_net_amount, actual_net_amount, delta, flagged (bool)
"""

import csv

DATA_DIR = "."

MDR_PCT = {"card": 0.02, "upi": 0.0, "netbanking": 0.015, "wallet": 0.018}
GST_PCT = 0.18
TOLERANCE = 1.0  # rupees — allow tiny rounding drift before flagging

def load_csv(path):
    with open(path, newline="") as f:
        return list(csv.DictReader(f))

txns = load_csv(f"{DATA_DIR}/settlement_report.csv")

results = []

for t in txns:
    method = t["payment_method"]
    gross = float(t["gross_amount"])
    refund_adj = float(t["refund_adjustment"])
    actual_net = float(t["net_amount"])

    expected_mdr = round(gross * MDR_PCT.get(method, 0.02), 2)
    expected_gst = round(expected_mdr * GST_PCT, 2)
    expected_net = round(gross - expected_mdr - expected_gst - refund_adj, 2)

    delta = round(actual_net - expected_net, 2)
    flagged = abs(delta) > TOLERANCE

    results.append({
        "transaction_id": t["transaction_id"],
        "payment_method": method,
        "gross_amount": gross,
        "expected_net_amount": expected_net,
        "actual_net_amount": actual_net,
        "delta": delta,
        "flagged": "yes" if flagged else "no",
    })

with open(f"{DATA_DIR}/fee_check_results.csv", "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=list(results[0].keys()))
    w.writeheader()
    w.writerows(results)

flagged_count = sum(1 for r in results if r["flagged"] == "yes")
print(f"Total transactions checked: {len(results)}")
print(f"Fee mismatches flagged: {flagged_count}")
for r in results:
    if r["flagged"] == "yes":
        print(f"  {r['transaction_id']}: expected {r['expected_net_amount']}, "
              f"actual {r['actual_net_amount']}, delta {r['delta']}")

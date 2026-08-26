"""
Generates synthetic reconciliation data for the Settlement Reconciliation &
Anomaly Copilot project:

  1. settlement_report.csv  - transaction-level rows, as a merchant would
                               export from the Razorpay dashboard
  2. bank_statement.csv     - one row per NEFT credit (settlement batch),
                               as it would appear on the merchant's bank
                               statement
  3. ground_truth.csv       - the answer key (label + matched bank_ref per
                               transaction). NOT fed to the agent — used only
                               to score match rate / precision / recall.
  4. anomaly_key.md         - human-readable description of every anomaly
                               injected, for the README / pitch video.

Anomaly types injected (mirrors real, cited merchant complaints):
  - missing_utr           : transaction has no UTR, can't be matched by ID
  - forex_markup_anomaly   : hidden extra deduction not reflected as a
                               labeled fee line (mirrors the real "8% forex
                               markup charged without disclosure" complaint)
  - duplicate_settlement_id: two unrelated batches were mistakenly tagged
                               with the same settlement_id
  - timing_mismatch        : bank credit lands well outside the normal
                               T+1/T+2 window
  - ambiguous_pair         : two genuinely ambiguous transactions (same
                               amount + date, no reliable ID) that a
                               responsible agent should escalate to a human
                               rather than auto-match
  - matched                : clean, normal transaction (majority case)
"""

import csv
import random
from datetime import datetime, timedelta

random.seed(42)

OUT_DIR = "."

PAYMENT_METHODS = ["card", "upi", "netbanking", "wallet"]
MDR_PCT = {"card": 0.02, "upi": 0.0, "netbanking": 0.015, "wallet": 0.018}
GST_PCT = 0.18

START_DATE = datetime(2026, 6, 1)
NUM_BATCHES = 14
TXNS_PER_BATCH_RANGE = (8, 13)

rows_txn = []
rows_bank = []
rows_truth = []

txn_counter = 1
bank_ref_counter = 1


def new_txn_id():
    global txn_counter
    tid = f"T{txn_counter:04d}"
    txn_counter += 1
    return tid


def new_bank_ref():
    global bank_ref_counter
    ref = f"BNK{bank_ref_counter:04d}"
    bank_ref_counter += 1
    return ref


def money(x):
    return round(x, 2)


# Decide which batches get which anomaly (spread across the 14 batches)
batch_anomaly_plan = {
    0: "clean",
    1: "clean",
    2: "missing_utr",
    3: "clean",
    4: "forex_markup_anomaly",
    5: "clean",
    6: "duplicate_settlement_id_A",   # paired with batch 7
    7: "duplicate_settlement_id_B",
    8: "clean",
    9: "timing_mismatch",
    10: "clean",
    11: "ambiguous_pair",
    12: "missing_utr",
    13: "clean",
}

pending_ambiguous = []  # collect ambiguous txns to finalize matched bank refs

for batch_idx in range(NUM_BATCHES):
    settlement_id = f"S{batch_idx+1:03d}"
    anomaly = batch_anomaly_plan[batch_idx]

    payment_date = START_DATE + timedelta(days=batch_idx * 2)
    # normal settlement cycle: T+1 for UPI, T+2 for others
    settlement_date = payment_date + timedelta(days=2)

    n_txns = random.randint(*TXNS_PER_BATCH_RANGE)
    batch_net_total = 0.0
    batch_txn_ids = []

    utr = f"UTR{100000 + batch_idx}"

    for i in range(n_txns):
        tid = new_txn_id()
        order_id = f"ORD{random.randint(10000,99999)}"
        if anomaly == "forex_markup_anomaly" and i == 0:
            method = "card"  # forex markup only applies to card transactions
        else:
            method = random.choice(PAYMENT_METHODS)
        gross = money(random.uniform(300, 9000))
        mdr_fee = money(gross * MDR_PCT[method])
        gst_on_mdr = money(mdr_fee * GST_PCT)
        refund_adj = 0.0
        forex_fee = 0.0
        label = "matched"
        row_utr = utr
        row_settlement_id = settlement_id
        row_payment_date = payment_date
        row_settlement_date = settlement_date

        # --- inject anomalies per batch ---
        if anomaly == "missing_utr" and i == 0:
            row_utr = ""  # UTR missing on this one transaction
            label = "missing_utr"

        if anomaly == "forex_markup_anomaly" and i == 0:
            forex_fee = money(gross * 0.08)  # undisclosed 8% forex markup
            label = "forex_markup_anomaly"

        if anomaly == "timing_mismatch" and i == 0:
            label = "timing_mismatch"  # batch-level delay, flagged on this txn as representative

        net_amount = money(gross - mdr_fee - gst_on_mdr - refund_adj - forex_fee)

        rows_txn.append({
            "transaction_id": tid,
            "order_id": order_id,
            "payment_date": row_payment_date.strftime("%Y-%m-%d"),
            "settlement_date": row_settlement_date.strftime("%Y-%m-%d"),
            "settlement_id": row_settlement_id,
            "utr": row_utr,
            "payment_method": method,
            "gross_amount": gross,
            "mdr_fee": mdr_fee,
            "gst_on_mdr": gst_on_mdr,
            "refund_adjustment": refund_adj,
            "net_amount": net_amount,
        })

        batch_net_total += net_amount
        batch_txn_ids.append((tid, label, net_amount))

    # --- handle ambiguous_pair specially: two txns, same amount+date, no UTR ---
    if anomaly == "ambiguous_pair":
        amt = money(random.uniform(1000, 3000))
        d = payment_date
        for j in range(2):
            tid = new_txn_id()
            order_id = f"ORD{random.randint(10000,99999)}"
            mdr_fee = money(amt * MDR_PCT["upi"])
            gst_on_mdr = money(mdr_fee * GST_PCT)
            net_amount = money(amt - mdr_fee - gst_on_mdr)
            rows_txn.append({
                "transaction_id": tid,
                "order_id": order_id,
                "payment_date": d.strftime("%Y-%m-%d"),
                "settlement_date": (d + timedelta(days=2)).strftime("%Y-%m-%d"),
                "settlement_id": "",       # no settlement_id assigned yet
                "utr": "",                  # no UTR either -> genuinely ambiguous
                "payment_method": "upi",
                "gross_amount": amt,
                "mdr_fee": mdr_fee,
                "gst_on_mdr": gst_on_mdr,
                "refund_adjustment": 0.0,
                "net_amount": net_amount,
            })
            batch_net_total += net_amount
            batch_txn_ids.append((tid, "ambiguous_pair", net_amount))
        n_txns += 2

    # --- create bank credit row(s) for this batch ---
    credit_date = settlement_date if anomaly != "timing_mismatch" else payment_date + timedelta(days=7)

    if anomaly == "duplicate_settlement_id_A":
        # this batch's bank credit will accidentally share settlement_id with batch 7
        ref = new_bank_ref()
        rows_bank.append({
            "bank_ref": ref,
            "credit_date": credit_date.strftime("%Y-%m-%d"),
            "credit_amount": money(batch_net_total),
            "narration": f"NEFT CR RAZORPAY SETL {settlement_id} UTR {utr}",
            "linked_settlement_id": settlement_id,
        })
        for tid, label, amt in batch_txn_ids:
            rows_truth.append((tid, "duplicate_settlement_id", ref))
        continue

    if anomaly == "duplicate_settlement_id_B":
        # reuse batch 6's settlement_id label on this batch's bank narration (data error)
        ref = new_bank_ref()
        rows_bank.append({
            "bank_ref": ref,
            "credit_date": credit_date.strftime("%Y-%m-%d"),
            "credit_amount": money(batch_net_total),
            "narration": f"NEFT CR RAZORPAY SETL S007 UTR {utr}",  # wrong/duplicate ID on purpose
            "linked_settlement_id": "S007",  # collides with batch idx 6's real id
        })
        for tid, label, amt in batch_txn_ids:
            rows_truth.append((tid, "duplicate_settlement_id", ref))
        continue

    if anomaly == "forex_markup_anomaly":
        # bank credit is LOWER than the settlement report implies, because the
        # forex markup fee was silently deducted before crediting and never
        # itemized as a labeled fee line in the settlement report.
        ref = new_bank_ref()
        rows_bank.append({
            "bank_ref": ref,
            "credit_date": credit_date.strftime("%Y-%m-%d"),
            "credit_amount": money(batch_net_total),  # already reflects the hidden forex_fee deduction above
            "narration": f"NEFT CR RAZORPAY SETL {settlement_id} UTR {utr}",
            "linked_settlement_id": settlement_id,
        })
        for tid, label, amt in batch_txn_ids:
            rows_truth.append((tid, label, ref))
        continue

    if anomaly == "ambiguous_pair":
        # deliberately split the credit into two near-identical small credits
        # with no clean narration link -> agent should NOT confidently guess
        ref1, ref2 = new_bank_ref(), new_bank_ref()
        half = money(batch_net_total / 2)
        rows_bank.append({
            "bank_ref": ref1,
            "credit_date": credit_date.strftime("%Y-%m-%d"),
            "credit_amount": half,
            "narration": "NEFT CR RAZORPAY SETL BATCH UTR UNAVAILABLE",
            "linked_settlement_id": "",
        })
        rows_bank.append({
            "bank_ref": ref2,
            "credit_date": credit_date.strftime("%Y-%m-%d"),
            "credit_amount": money(batch_net_total - half),
            "narration": "NEFT CR RAZORPAY SETL BATCH UTR UNAVAILABLE",
            "linked_settlement_id": "",
        })
        for tid, label, amt in batch_txn_ids:
            ref_guess = "AMBIGUOUS"
            rows_truth.append((tid, "ambiguous_pair", ref_guess))
        continue

    # default / clean / missing_utr / timing_mismatch batches: one normal credit
    ref = new_bank_ref()
    rows_bank.append({
        "bank_ref": ref,
        "credit_date": credit_date.strftime("%Y-%m-%d"),
        "credit_amount": money(batch_net_total),
        "narration": f"NEFT CR RAZORPAY SETL {settlement_id} UTR {utr}",
        "linked_settlement_id": settlement_id,
    })
    for tid, label, amt in batch_txn_ids:
        final_label = "timing_mismatch" if anomaly == "timing_mismatch" else label
        rows_truth.append((tid, final_label, ref))


# --- write CSVs ---
import os
os.makedirs(OUT_DIR, exist_ok=True)

with open(f"{OUT_DIR}/settlement_report.csv", "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=list(rows_txn[0].keys()))
    w.writeheader()
    w.writerows(rows_txn)

with open(f"{OUT_DIR}/bank_statement.csv", "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=list(rows_bank[0].keys()))
    w.writeheader()
    w.writerows(rows_bank)

with open(f"{OUT_DIR}/ground_truth.csv", "w", newline="") as f:
    w = csv.writer(f)
    w.writerow(["transaction_id", "true_label", "true_matched_bank_ref"])
    for r in rows_truth:
        w.writerow(r)

# --- anomaly key (human-readable, for README / pitch video) ---
anomaly_summary = """# Anomaly Key (answer key — for scoring & README, not agent input)

This dataset has {n_txn} transactions across {n_batch} settlement batches, with the
following anomalies deliberately injected:

| Anomaly type | Batch(es) | What it simulates |
|---|---|---|
| missing_utr | S003, S013 | Transaction has no UTR — can't be matched by ID, must fall back to amount+date, or flagged if ambiguous |
| forex_markup_anomaly | S005 | Hidden 8% forex markup deducted but never itemized as a labeled fee line (mirrors real merchant complaint of undisclosed forex charges) |
| duplicate_settlement_id | S007 / S008 | Two unrelated batches were mistakenly tagged with the same settlement_id — a naive matcher would misattribute one batch's transactions to the other's bank credit |
| timing_mismatch | S010 | Bank credit lands 7 days after payment, well outside the normal T+1/T+2 settlement window |
| ambiguous_pair | S012 | Two transactions with identical-ish amounts, no UTR, and a bank credit split into two unlabeled halves — genuinely unresolvable without human input. The agent should escalate, not guess. |
| matched | all others | Clean, normal transactions that should reconcile cleanly at ~100% confidence |

Use `ground_truth.csv` to compute:
- **Match rate %** = correctly matched transactions / total transactions
- **Precision/recall per anomaly type**
- **₹ reconciled vs ₹ unresolved**

Do NOT feed this file or this document into the matching/classification agent —
it exists purely to score the agent's output.
""".format(n_txn=len(rows_txn), n_batch=NUM_BATCHES)

with open(f"{OUT_DIR}/anomaly_key.md", "w") as f:
    f.write(anomaly_summary)

print(f"transactions: {len(rows_txn)}")
print(f"bank credit rows: {len(rows_bank)}")
print(f"ground truth rows: {len(rows_truth)}")

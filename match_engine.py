"""
Reconciliation matching engine — Day 2, Part 1.

Pure deterministic logic, no LLM. This is intentional and worth stating in
the pitch: we don't spend AI reasoning on problems that exact logic already
solves cleanly. The LLM only gets called (in classify.py, next step) on the
leftovers this engine can't confidently resolve.

Matching strategy, in priority order:
  1. Exact match: transaction.settlement_id -> bank.linked_settlement_id
     (this is how it SHOULD work in a clean world)
  2. Fallback: for transactions with no settlement_id/UTR, or where the
     settlement_id points at a bank row whose narration/id looks corrupted
     (e.g. duplicate ID pointing at two different bank rows), try to
     resolve by summing candidate transaction groups and comparing totals
     against unclaimed bank credit amounts within a date window.
  3. Anything left unresolved (or resolved with low confidence) gets
     passed downstream to the anomaly classifier instead of being guessed.

Outputs:
  - match_results.csv : per-transaction match outcome + confidence + reason
  - batch summary printed to stdout
"""

import csv
from collections import defaultdict
from datetime import datetime

DATA_DIR = "/mnt/user-data/outputs"

def load_csv(path):
    with open(path, newline="") as f:
        return list(csv.DictReader(f))

txns = load_csv(f"{DATA_DIR}/settlement_report.csv")
bank_rows = load_csv(f"{DATA_DIR}/bank_statement.csv")

# index bank rows by linked_settlement_id (may collide on duplicates -> list)
bank_by_settlement_id = defaultdict(list)
for b in bank_rows:
    sid = b["linked_settlement_id"].strip()
    if sid:
        bank_by_settlement_id[sid].append(b)

# group transactions by settlement_id (empty string = "no id" bucket)
txns_by_settlement_id = defaultdict(list)
for t in txns:
    txns_by_settlement_id[t["settlement_id"].strip()].append(t)

results = []  # list of dicts: transaction_id, matched_bank_ref, confidence, reason, needs_review

def parse_date(s):
    return datetime.strptime(s, "%Y-%m-%d")

# --- Pass 1: exact settlement_id match, only when it's unambiguous ---
for sid, group in txns_by_settlement_id.items():
    if sid == "":
        continue  # handled in pass 2 (no id at all)

    bank_matches = bank_by_settlement_id.get(sid, [])

    if len(bank_matches) == 1:
        bank_row = bank_matches[0]
        group_total = round(sum(float(t["net_amount"]) for t in group), 2)
        bank_amount = round(float(bank_row["credit_amount"]), 2)
        diff = round(abs(group_total - bank_amount), 2)

        if diff <= 0.01:
            for t in group:
                # even though the batch ties out on amount, a transaction can
                # still hide an issue the amount check alone won't catch:
                flags = []

                if t["utr"].strip() == "":
                    flags.append("UTR missing on this transaction - cannot "
                                 "independently verify against bank narration")

                settle_dt = parse_date(t["settlement_date"])
                credit_dt = parse_date(bank_row["credit_date"])
                gap_days = abs((credit_dt - settle_dt).days)
                if gap_days > 3:
                    flags.append(f"bank credit landed {gap_days} days from "
                                 f"stated settlement date - outside normal T+1/T+2 window")

                if flags:
                    results.append({
                        "transaction_id": t["transaction_id"],
                        "matched_bank_ref": bank_row["bank_ref"],
                        "confidence": "medium",
                        "reason": "; ".join(flags),
                        "needs_review": "yes",
                    })
                else:
                    results.append({
                        "transaction_id": t["transaction_id"],
                        "matched_bank_ref": bank_row["bank_ref"],
                        "confidence": "high",
                        "reason": "exact settlement_id match, amounts tie out",
                        "needs_review": "no",
                    })
        else:
            for t in group:
                results.append({
                    "transaction_id": t["transaction_id"],
                    "matched_bank_ref": bank_row["bank_ref"],
                    "confidence": "medium",
                    "reason": f"settlement_id matched but batch total ({group_total}) "
                              f"vs bank credit ({bank_amount}) differ by {diff}",
                    "needs_review": "yes",
                })
    elif len(bank_matches) > 1:
        candidate_refs = ",".join(b["bank_ref"] for b in bank_matches)
        for t in group:
            results.append({
                "transaction_id": t["transaction_id"],
                "matched_bank_ref": "",
                "confidence": "low",
                "reason": f"settlement_id '{sid}' maps to multiple bank credits "
                          f"({candidate_refs}) - likely duplicate/corrupted ID, needs human review",
                "needs_review": "yes",
            })
    else:
        for t in group:
            results.append({
                "transaction_id": t["transaction_id"],
                "matched_bank_ref": "",
                "confidence": "low",
                "reason": f"settlement_id '{sid}' not found in bank statement",
                "needs_review": "yes",
            })

# --- Pass 2: no settlement_id at all (missing_utr / ambiguous_pair cases) ---
no_id_txns = txns_by_settlement_id.get("", [])

unclaimed_bank = [b for b in bank_rows if b["linked_settlement_id"].strip() == ""]

for t in no_id_txns:
    t_date = parse_date(t["payment_date"])

    candidates = []
    for b in unclaimed_bank:
        b_date = parse_date(b["credit_date"])
        if abs((b_date - t_date).days) <= 3:
            candidates.append(b)

    if len(candidates) == 1:
        results.append({
            "transaction_id": t["transaction_id"],
            "matched_bank_ref": candidates[0]["bank_ref"],
            "confidence": "low",
            "reason": "no settlement_id/UTR; single plausible unclaimed bank "
                      "credit found within date window, but unverified by amount",
            "needs_review": "yes",
        })
    else:
        cand_refs = ",".join(c["bank_ref"] for c in candidates) if candidates else "none"
        results.append({
            "transaction_id": t["transaction_id"],
            "matched_bank_ref": "",
            "confidence": "none",
            "reason": f"no settlement_id/UTR and {len(candidates)} plausible bank "
                      f"credit(s) found ({cand_refs}) - cannot resolve without human input",
            "needs_review": "yes",
        })

# --- write results ---
with open(f"{DATA_DIR}/match_results.csv", "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=["transaction_id", "matched_bank_ref", "confidence", "reason", "needs_review"])
    w.writeheader()
    w.writerows(results)

# --- quick self-check against ground truth (dev-only sanity check) ---
truth = {r["transaction_id"]: r for r in load_csv(f"{DATA_DIR}/ground_truth.csv")}
result_by_id = {r["transaction_id"]: r for r in results}

total = len(truth)
high_conf_matches = sum(1 for r in results if r["confidence"] == "high")
flagged_for_review = sum(1 for r in results if r["needs_review"] == "yes")

anomalous_ids = {tid for tid, r in truth.items() if r["true_label"] != "matched"}
correctly_flagged_anomalies = sum(
    1 for tid in anomalous_ids if result_by_id.get(tid, {}).get("needs_review") == "yes"
)

clean_ids = {tid for tid, r in truth.items() if r["true_label"] == "matched"}
clean_auto_matched = sum(
    1 for tid in clean_ids if result_by_id.get(tid, {}).get("confidence") == "high"
)

print(f"Total transactions: {total}")
print(f"Auto-matched with HIGH confidence: {high_conf_matches} ({high_conf_matches/total:.1%})")
print(f"Flagged for human review: {flagged_for_review} ({flagged_for_review/total:.1%})")
print("--- accuracy check vs ground truth ---")
print(f"Clean transactions correctly auto-matched (high conf): {clean_auto_matched}/{len(clean_ids)} ({clean_auto_matched/len(clean_ids):.1%})")
print(f"True anomalies correctly flagged for review: {correctly_flagged_anomalies}/{len(anomalous_ids)} ({correctly_flagged_anomalies/len(anomalous_ids):.1%})")

"""
Audit report generator — Day 2, final stage.

Merges the outputs of:
  - match_engine.py       (deterministic ID/amount matching)
  - fee_check.py           (deterministic fee recomputation)
  - classify.py            (LLM classification of the leftovers)

into the single deliverable a merchant finance team actually wants:
  - Overall match rate
  - Rupees reconciled vs unresolved
  - Anomaly breakdown by type (count + rupee value)
  - A clean exceptions list (CSV) they can act on directly

Run this AFTER classify.py has been run with a real API key — if
classified_anomalies.csv still has UNCLASSIFIED_NO_API_KEY rows, this
script will still run but will report those as "pending classification"
rather than a resolved anomaly type.
"""

import csv
import json

DATA_DIR = "."


def load_csv(path):
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


txns = {r["transaction_id"]: r for r in load_csv(f"{DATA_DIR}/settlement_report.csv")}
match_results = {r["transaction_id"]: r for r in load_csv(f"{DATA_DIR}/match_results.csv")}
fee_results = {r["transaction_id"]: r for r in load_csv(f"{DATA_DIR}/fee_check_results.csv")}

try:
    classified = {r["transaction_id"]: r for r in load_csv(f"{DATA_DIR}/classified_anomalies.csv")}
except FileNotFoundError:
    classified = {}

total_txns = len(txns)
total_value = sum(float(t["net_amount"]) for t in txns.values())

exceptions = []
resolved_clean = 0
resolved_clean_value = 0.0

for tid, t in txns.items():
    match = match_results.get(tid, {})
    fee = fee_results.get(tid, {})
    cls = classified.get(tid)

    is_clean = (match.get("needs_review") == "no" and fee.get("flagged") != "yes")

    if is_clean:
        resolved_clean += 1
        resolved_clean_value += float(t["net_amount"])
        continue

    # this transaction is an exception of some kind
    if cls:
        label = cls.get("label", "pending_classification")
        confidence = cls.get("confidence", "")
        needs_review = cls.get("needs_human_review", "true")
        explanation = cls.get("explanation", "")
        if label == "UNCLASSIFIED_NO_API_KEY":
            label = "pending_classification"
            explanation = "Run classify.py with ANTHROPIC_API_KEY set to generate explanation."
    else:
        label = "pending_classification"
        confidence = ""
        needs_review = "true"
        explanation = "Not yet passed through classifier."

    exceptions.append({
        "transaction_id": tid,
        "order_id": t["order_id"],
        "net_amount": t["net_amount"],
        "anomaly_type": label,
        "confidence": confidence,
        "needs_human_review": needs_review,
        "explanation": explanation,
        "matcher_reason": match.get("reason", ""),
    })

unresolved_value = sum(float(e["net_amount"]) for e in exceptions)

# --- anomaly breakdown ---
breakdown = {}
for e in exceptions:
    label = e["anomaly_type"]
    if label not in breakdown:
        breakdown[label] = {"count": 0, "value": 0.0}
    breakdown[label]["count"] += 1
    breakdown[label]["value"] += float(e["net_amount"])

# --- write exceptions list ---
with open(f"{DATA_DIR}/exceptions_list.csv", "w", newline="") as f:
    fieldnames = ["transaction_id", "order_id", "net_amount", "anomaly_type",
                  "confidence", "needs_human_review", "explanation", "matcher_reason"]
    w = csv.DictWriter(f, fieldnames=fieldnames)
    w.writeheader()
    w.writerows(exceptions)

# --- write audit summary (JSON, for the dashboard to consume) ---
summary = {
    "total_transactions": total_txns,
    "total_value": round(total_value, 2),
    "clean_matched_count": resolved_clean,
    "clean_matched_value": round(resolved_clean_value, 2),
    "match_rate_pct": round(resolved_clean / total_txns * 100, 1),
    "exceptions_count": len(exceptions),
    "exceptions_value": round(unresolved_value, 2),
    "anomaly_breakdown": {
        k: {"count": v["count"], "value": round(v["value"], 2)}
        for k, v in sorted(breakdown.items(), key=lambda kv: -kv[1]["count"])
    },
}

with open(f"{DATA_DIR}/audit_summary.json", "w") as f:
    json.dump(summary, f, indent=2)

# --- print human-readable summary ---
print("=" * 60)
print("SETTLEMENT RECONCILIATION AUDIT REPORT")
print("=" * 60)
print(f"Total transactions:     {total_txns}")
print(f"Total value:            Rs {total_value:,.2f}")
print()
print(f"Auto-reconciled:        {resolved_clean} ({summary['match_rate_pct']}%)")
print(f"  Value reconciled:     Rs {resolved_clean_value:,.2f}")
print()
print(f"Exceptions flagged:     {len(exceptions)}")
print(f"  Value under review:   Rs {unresolved_value:,.2f}")
print()
print("Anomaly breakdown:")
for label, v in summary["anomaly_breakdown"].items():
    print(f"  {label:30s} count={v['count']:3d}   value=Rs {v['value']:,.2f}")
print("=" * 60)
print(f"\nWrote exceptions_list.csv ({len(exceptions)} rows)")
print("Wrote audit_summary.json")

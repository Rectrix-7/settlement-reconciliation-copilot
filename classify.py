"""
Anomaly classifier — Day 2, Part 2b. This is the only stage that calls an
LLM, and only on the leftovers the deterministic stages (match_engine.py,
fee_check.py) couldn't confidently resolve. That's a deliberate design
choice worth stating in the pitch: exact-match problems get exact-match
logic; only genuine judgment calls go to the model.

Input per flagged transaction: structured deltas only (not raw dumps) —
what the matcher/fee-checker found, and why. The model's job is to:
  1. Assign one label from the fixed taxonomy
  2. Give a confidence score (0-1)
  3. Write a one-sentence, merchant-readable explanation
  4. Decide needs_human_review (true/false) — the model is explicitly
     instructed to prefer escalating over guessing when evidence is thin

Requires ANTHROPIC_API_KEY in the environment (e.g. via a local .env file
loaded by your shell / python-dotenv — this script does NOT read .env
directly, keep secrets out of committed code).

Output: classified_anomalies.csv
"""

import csv
import json
import os
import sys

from dotenv import load_dotenv
load_dotenv()

DATA_DIR = "."

TAXONOMY = [
    "missing_utr",
    "forex_markup_anomaly",
    "duplicate_settlement_id",
    "timing_mismatch",
    "ambiguous_pair",
    "fee_mismatch_other",
]

SYSTEM_PROMPT = f"""You are a payment settlement reconciliation analyst assistant.
You will be given structured evidence about ONE transaction that a deterministic
matching/fee-check system could not confidently resolve on its own.

Classify it into exactly one of these labels: {", ".join(TAXONOMY)}

Rules:
- Base your answer ONLY on the structured evidence given. Do not invent facts.
- If the evidence is genuinely insufficient or contradictory, set
  needs_human_review to true and give a lower confidence score. Prefer
  escalating over guessing — a wrong confident answer is worse than an
  honest "needs review."
- confidence is a number from 0 to 1.
- explanation must be ONE sentence, plain language, written for a merchant
  finance team member (not a developer).

Respond with ONLY a JSON object, no other text, no markdown fences:
{{"label": "...", "confidence": 0.0, "needs_human_review": true, "explanation": "..."}}
"""

def load_csv(path):
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def build_evidence(txn_id, match_row, fee_row):
    """Assemble structured evidence for one transaction — no raw text dumps."""
    evidence = {"transaction_id": txn_id}
    if match_row:
        evidence["match_engine_finding"] = {
            "confidence": match_row.get("confidence"),
            "reason": match_row.get("reason"),
            "matched_bank_ref": match_row.get("matched_bank_ref") or None,
        }
    if fee_row and fee_row.get("flagged") == "yes":
        evidence["fee_check_finding"] = {
            "expected_net_amount": fee_row.get("expected_net_amount"),
            "actual_net_amount": fee_row.get("actual_net_amount"),
            "delta": fee_row.get("delta"),
        }
    return evidence


def classify_with_llm(client, model, evidence):
    resp = client.messages.create(
        model=model,
        max_tokens=300,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": json.dumps(evidence)}],
    )
    text = "".join(block.text for block in resp.content if block.type == "text").strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {
            "label": "fee_mismatch_other",
            "confidence": 0.0,
            "needs_human_review": True,
            "explanation": f"Model returned unparseable output: {text[:150]}",
        }


def main():
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    model = os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-4-5")

    match_results = {r["transaction_id"]: r for r in load_csv(f"{DATA_DIR}/match_results.csv")}
    fee_results = {r["transaction_id"]: r for r in load_csv(f"{DATA_DIR}/fee_check_results.csv")}

    # candidates for LLM review: anything the matcher flagged, OR anything
    # the fee-checker flagged (even if the matcher was confident about it —
    # that's exactly the forex case)
    candidate_ids = set()
    for tid, r in match_results.items():
        if r.get("needs_review") == "yes":
            candidate_ids.add(tid)
    for tid, r in fee_results.items():
        if r.get("flagged") == "yes":
            candidate_ids.add(tid)

    print(f"Candidates for classification: {len(candidate_ids)}")

    if not api_key:
        print("\nNo ANTHROPIC_API_KEY found in environment.")
        print("Set it in your shell (e.g. `export ANTHROPIC_API_KEY=...` or via")
        print("python-dotenv loading your local .env) and re-run this script.")
        print("Writing evidence-only output so the pipeline can still be inspected.")
        rows = []
        for tid in sorted(candidate_ids):
            evidence = build_evidence(tid, match_results.get(tid), fee_results.get(tid))
            rows.append({
                "transaction_id": tid,
                "label": "UNCLASSIFIED_NO_API_KEY",
                "confidence": "",
                "needs_human_review": "true",
                "explanation": "",
                "evidence": json.dumps(evidence),
            })
        with open(f"{DATA_DIR}/classified_anomalies.csv", "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
        print(f"Wrote {len(rows)} rows (evidence only) to classified_anomalies.csv")
        return

    import anthropic
    client = anthropic.Anthropic(api_key=api_key)

    rows = []
    for i, tid in enumerate(sorted(candidate_ids), 1):
        evidence = build_evidence(tid, match_results.get(tid), fee_results.get(tid))
        result = classify_with_llm(client, model, evidence)
        rows.append({
            "transaction_id": tid,
            "label": result.get("label", ""),
            "confidence": result.get("confidence", ""),
            "needs_human_review": str(result.get("needs_human_review", True)).lower(),
            "explanation": result.get("explanation", ""),
            "evidence": json.dumps(evidence),
        })
        print(f"[{i}/{len(candidate_ids)}] {tid}: {result.get('label')} "
              f"(conf {result.get('confidence')}, review={result.get('needs_human_review')})")

    with open(f"{DATA_DIR}/classified_anomalies.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    print(f"\nWrote {len(rows)} classified rows to classified_anomalies.csv")


if __name__ == "__main__":
    main()

# Reviewing posted cash for a reverse-split ticket

Use a private, locally saved Activity Flex XML statement and the closed live ticket journal. The reviewer attributes posted cash transaction IDs to cost categories and checks for later charges and obligations. The program verifies the stock executions, commission, signed cash movements and closing-period evidence against Flex. Statements requiring allocation of aggregated account fees, identification of an ambiguous instrument, or share-changing corporate-action accounting remain open for review.

Store the receipt beside the private statement. Its format is shown below using fictional values. Include every actual fill, including fills on partially cancelled orders. Use the exact scope and original bytes of the statement covered by the review. Use a new receipt for a corrected statement and preserve both versions in the private record.

```json
{
  "schema": "rs_ticket_settlement_review.v1",
  "account": "U0000000",
  "policy_hash": "<exact journal policy hash>",
  "entry_ref": "RSLIVE|<entry reference>",
  "conid": 111111,
  "currency": "USD",
  "reviewed_by": "<operator>",
  "reviewed_at": "2026-12-02T21:30:00Z",
  "closing_shares": 0,
  "outstanding_obligations": [],
  "statement_sha256": "<SHA-256 hex of the original XML bytes>",
  "executions": [
    {"order_ref": "RSLIVE|<entry reference>", "exec_id": "<broker execution A>", "side": "SELL", "shares": 10, "price": "7.00"},
    {"order_ref": "RSLIVE|<cover reference>", "exec_id": "<broker execution B>", "side": "BUY", "shares": 10, "price": "6.80"}
  ],
  "commission_usd": "-0.50",
  "charges_final": true,
  "cash_transaction_categories": {"<posted borrow transaction ID>": "borrow"},
  "cash_adjustments_usd": {
    "borrow": "-0.07",
    "additional_fees": "0",
    "payments_in_lieu": "0",
    "corporate_actions": "0",
    "other": "0"
  }
}
```

Use one dated closing-period account statement spanning the fills and their settlement dates. Include Trades, OpenPositions, CashTransactions, CorporateActions, and BorrowFeeDetails or HardToBorrowDetails, even for empty sections. Execution-level stock Trade rows must include the IB execution ID, owned order reference, contract ID, BUY/SELL, signed quantity, trade price, settlement date, USD currency, signed IB commission, and USD commission currency. When provided, proceeds must agree with signed quantity and price. A trade cancellation/correction marker requires separate review.

List each attributable Flex cash transaction ID once under `cash_transaction_categories`. Bind its signed USD amount to exactly one cost category. All five category totals, including explicit zeroes, must equal the posted rows. The same borrow charge appearing as fee detail and a posted cash movement is counted once. Missing evidence, a cash-in-lieu adjustment, a nonzero loan detail without a matching cash posting, or an unresolved allocation withholds net. A posted debit is negative and a credit positive. Gross executions already include spread and price impact.

Run the review locally:

```text
python -m _system.trading.rs_paper_executor.ticket_settlement --journal <live-journal> --entry-ref <owned-entry-ref> --receipt <private-review.json> --statement <private-flex.xml>
```

The statement must reflect the ticket's closing period. A nonzero reported position conflicts with a flat review. An unexpected same-contract execution (including a broker buy-in) needs independent attribution. A share-changing action in the supplied statement remains pending for separate corporate-action reconciliation. Check related or replacement contracts and cash in lieu in the private evidence. Record unresolved items in `outstanding_obligations`; explicitly use an empty list only when that review is complete.

The journal must contain a broker-flat receipt for this ticket's last order after the last fill. A legacy unbound flat event or a crash before that receipt is written leaves settlement pending. The watchdog keeps a “Journal flat, broker confirmation missing” handoff, including on subsequent days. The operator should compare the owned fills and final order state with independent statements and account-position evidence, and retain a dated review with the incident. An independent review can establish what happened for the operator; it does not manufacture the missing broker callback. Keep the journal intact. A flat local journal grants no authority for a new broker session, order, cover, or journal edit.

The library entry point is `review_ticket(journal_path, entry_ref, receipt, statement)`. It opens SQLite read-only and returns the source hash, status, and a redacted reason. A caller already reading the journal can use `review_ticket_snapshot(db, entry_ref, receipt, statement)` inside the same read transaction with `sqlite3.Row` as its row factory. Missing review, unsettled charges, open shares, or a nonterminal owned order return `pending` (CLI exit 1). Contradictory executions, identity, fees, currency, or source hash return `discrepancy` (exit 2). Only `reviewed_settled` (exit 0) publishes signed decimal strings for gross trade cash, commission, additional cash flows, and net dollars. Net equals gross plus commission plus additional cash flows. The result contains no account, ticker, ticket references, or statement details.

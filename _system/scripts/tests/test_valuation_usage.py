"""Daily counts may retire without suppressing the rest of admission."""
from datetime import datetime
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from llm_call_gate import DEFAULT_POLICY, evaluate


@pytest.mark.parametrize('consumer', ['valuation_underwriter', 'valuation_challenger'])
def test_only_daily_limits_retire_at_utc_cutover(consumer):
    policy = json.loads(DEFAULT_POLICY.read_text(encoding='utf-8'))

    def admission(stamp, role=consumer, evidence='fresh', reason='company_underwriting'):
        ledger = [dict(consumer=role, subject='TEST', status='reserved', timestamp=stamp,
                       run_id=str(i), evidence_hash=f'used{i}') for i in range(24)]
        return evaluate(consumer=role, subject='TEST', reason=reason, evidence_hash=evidence,
                        at=datetime.fromisoformat(stamp), policy_doc=policy, ledger=ledger)

    before, after = '2026-12-13T18:59:59-05:00', '2026-12-13T19:00:00-05:00'
    assert admission(before)['gate_reason'] == 'daily_repo_limit'
    assert admission(after)['approved'] and admission(after)['daily_limits_retired']
    assert admission(after, evidence='used4')['gate_reason'] == 'duplicate_evidence_hash'
    assert admission(after, evidence='')['gate_reason'] == 'missing_evidence_hash'
    assert admission(after, reason='unrelated')['gate_reason'] == 'reason_not_allowed'
    assert admission(after, role='valuation_builder')['gate_reason'] == 'daily_repo_limit'
    assert admission(after, role='marvin_research', reason='new_documents')['gate_reason'] == 'daily_repo_limit'
    policy['valuation_unlimited_daily_calls_from_utc'] = 'bad-date'
    assert admission(after)['gate_reason'] == 'daily_repo_limit'
    del policy['valuation_unlimited_daily_calls_from_utc']
    assert admission(after)['gate_reason'] == 'daily_repo_limit'

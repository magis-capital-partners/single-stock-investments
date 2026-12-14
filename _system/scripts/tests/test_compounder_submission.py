"""Submission planning must not write, rebind or reinterpret pending work."""
import copy
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent_proposals import normalize_proposal
from compounder_proposals import submission_plan


def proposal(binding='old'):
    return dict(ticker='TEST', agent='Codex', kind='valuation_assumption',
                provenance={'as_of': '2025-01-01', 'source_paths': ['test']},
                summary='Review', payload={'source_model_hash': binding, 'term': 5})


def test_exact_or_rebound_pending_ideas_are_not_submitted():
    inbox = [normalize_proposal(proposal())]
    snapshot = copy.deepcopy(inbox)
    assert submission_plan([proposal(), proposal('new')], inbox) == ([], ['TEST'], ['TEST'])
    assert inbox == snapshot
    assert submission_plan([proposal(), proposal(), proposal('new')], []) == ([proposal()], ['TEST'], ['TEST'])


def test_preserve_every_other_input_and_provenance():
    inbox = [normalize_proposal(proposal())]
    changes = [proposal('new') for _ in range(4)]
    changes[0]['payload']['term'] = 6
    changes[1]['provenance']['as_of'] = '2025-01-02'
    changes[2]['provenance']['source_paths'].append('another')
    changes[3]['payload']['updated_at'] = 'evidence-date'
    assert submission_plan(changes, inbox) == (changes, [], [])
    inbox[0]['status'] = 'rejected'
    assert submission_plan([proposal(), proposal('new')], inbox) == ([proposal('new')], [], ['TEST'])

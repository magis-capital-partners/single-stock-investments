"""Synthetic disclosure fragments model lossless compression of a split cash row."""
import copy
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from underwriting_transport import requested_table_display

START = '$ 12 $ 34 $ 56'
ROW = START + ' $ 78 $ 90 $ 270'
DOC = 'doc_123456789abcdef0'


def example():
    document = {'id': DOC, 'content_hash': 'b' * 64, 'form': '10-K',
                'source_url': 'https://www.sec.gov/Archives/edgar/data/101/000000010126000123/test.htm',
                'contexts': ['Payment schedule FY1 FY2 FY3 FY4 FY5 Total (in thousands) ' + ROW]}
    return {'packet': {'documents': [document]}, 'revision_feedback': {
        'evidence_requests': [{'detail': DOC + " row ends at '" + START + "'."}]}}


def test_requested_row_is_a_literal_read_only_copy_of_the_frozen_document():
    p = example()
    before = copy.deepcopy(p)
    d = p['packet']['documents'][0]
    display = requested_table_display(p)
    assert ROW in display and 'thousands' in display and DOC in display and d['content_hash'] in display
    assert 'row ends at' not in display and p == before


@pytest.mark.parametrize('change', ['unrelated', 'no-request', 'missing', 'no-hash',
                                    'no-continuation', 'ambiguous', 'split', 'wrong-form', 'duplicate'])
def test_do_not_infer_join_or_substitute_a_payment_row(change):
    p = example()
    d = p['packet']['documents'][0]
    if change == 'unrelated':
        d['id'] = 'doc_4433221144332211'
    elif change == 'no-request':
        p.pop('revision_feedback')
    elif change == 'missing':
        d['contexts'] = ['no applicable table']
    elif change == 'no-hash':
        d.pop('content_hash')
    elif change == 'no-continuation':
        d['contexts'] = [START]
    elif change == 'ambiguous':
        d['contexts'].append(START + ' $ 99')
    elif change == 'split':
        d['contexts'] = [START + ' ', '$ 78 $ 90 $ 270']
    elif change == 'wrong-form':
        d['form'] = 'market_data'
    elif change == 'duplicate':
        p['packet']['documents'].append(copy.deepcopy(d))
    assert requested_table_display(p) == ''


def test_duplicate_contexts_keep_one_source_with_the_full_header():
    p = example()
    p['packet']['documents'][0]['contexts'].extend([ROW, 'z'*12000+' '+ROW+' '+'y'*12000])
    s = requested_table_display(p)
    assert s.count(ROW) == 1 and len(s) < 4000


def test_longer_number_is_not_a_matching_row():
    p = example()
    p['packet']['documents'][0]['contexts'] = [START+'0 $ 78 $ 90']
    assert not requested_table_display(p)


def test_display_has_its_own_receipt_and_does_not_displace_the_packet(tmp_path, monkeypatch):
    import underwriting_codex as native
    import underwriting_pipeline as pipeline
    import underwriting_transport as transport
    from test_underwriting_pipeline import company_root, packet, contract, mock_stages

    company_root(tmp_path)
    work, calls, state = tmp_path/'work', [], {}
    payload = example()
    payload['packet'] = {**packet(), **payload['packet']}
    execute = mock_stages(contract(), calls)
    original = pipeline.stage_hash(tmp_path, 'author', payload)
    display = requested_table_display(payload)
    body = transport.render(payload)

    def run():
        receipt = pipeline.call_stage(tmp_path, work, 'TEST', 'author', payload, state, execute=execute)[1]
        prompt = (work/'cache/TEST'/receipt['input_hash']/'prompt.txt').read_text(encoding='utf-8')
        return receipt['input_hash'], prompt

    changed, prompt = run()
    assert changed != original and prompt.endswith(display + body)
    assert run()[0] == changed and calls == ['author']
    # Even one extra character over the reader limit needs the original
    # complete encoding, with its original cache identity.
    monkeypatch.setattr(native, 'MAX_INPUT_CHARACTERS', native.input_characters(prompt)-1)
    unmodified, plain = run()
    assert unmodified == original and plain.endswith(body) and display not in plain
    assert calls == ['author', 'author']

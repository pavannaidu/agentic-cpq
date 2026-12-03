from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from server import openai_agent
from server.models import DraftLineItem


def _lines():
    return [DraftLineItem(sku='EQUIP-CHAIR-CORE', title='Core chair', category='equipment', quantity=5, unit_price=18_900, total_price=94_500)]


def _state(status='approved'):
    return {
        'status': 'draft', 'version': 7, 'revision_number': 2, 'quote_id': None,
        'approval': {
            'status': status, 'required_role': 'vp', 'decision_role': 'vp',
            'snapshot_digest': 'private-digest', 'internal_snapshot': {'supplier_cost': 200},
            'confirmation_token': 'must-not-enter-context',
        },
        'quote_details': {'quote_name': 'North clinic expansion', 'ship_to': '10 Example Lane', 'notes': 'Two new rooms', 'internal_margin': 42},
        'customer_status': 'not_sent', 'po_reference': '',
    }


def test_approved_commercial_revision_satisfies_hold_without_erasing_policy_facts():
    snapshot = openai_agent._current_quote_snapshot(_lines(), 80_000, _state())
    assert snapshot['total'] == 94_500
    assert snapshot['quote_total_approval_required'] is True
    assert snapshot['approval_policy_triggered'] is True
    assert snapshot['approval_required'] is False
    assert snapshot['approval_count'] == 0
    assert snapshot['approval_status'] == 'approved'
    assert 'current commercial revision' in snapshot['approval_summary']


def test_pending_and_stale_answers_never_claim_pdf_is_approved():
    pending = openai_agent._current_quote_approval_answer('Is this quote approved?', _lines(), quote_state=_state('pending'))
    stale = openai_agent._current_quote_approval_answer('Is this quote approved?', _lines(), quote_state=_state('stale'))
    assert 'awaiting VP approval' in pending
    assert 'on hold' in pending
    assert 'no longer matches' in stale
    assert 'submit the current revision' in stale


def test_full_quote_review_with_approval_uses_agent_instead_of_narrow_shortcut():
    query = (
        'Review this existing generated Cedar Grove quote before we share it. '
        'Summarize scope, amount, approval, customer details, and what to verify. '
        'Do not change the quote or create another version.'
    )
    assert openai_agent._current_quote_approval_answer(query, _lines(), quote_state=_state()) is None
    answer = openai_agent._current_quote_approval_answer('Is this quote approved?', _lines(), quote_state=_state())
    assert 'Approval is satisfied' in answer


def test_quote_state_projection_excludes_internal_snapshots_and_keeps_bounded_business_fields():
    state = _state()
    state['quote_details']['notes'] = 'x' * 2000
    projected = openai_agent._sales_quote_state(state)
    assert projected['quote_details']['quote_name'] == 'North clinic expansion'
    assert len(projected['quote_details']['notes']) == 800
    assert projected['approval']['status'] == 'approved'
    encoded = json.dumps(projected)
    for private_value in ['supplier_cost', 'private-digest', 'must-not-enter-context', 'internal_margin']:
        assert private_value not in encoded


def test_new_operational_account_prefetch_uses_profile_without_fabricating_history(monkeypatch):
    account = {'account_id': 'acct-local', 'name': 'Cedar Grove Dental', 'segment': 'Standard', 'region': 'West', 'source': 'app', 'account_record_type': 'operational_account'}
    monkeypatch.setattr(openai_agent, 'account_lookup', lambda: {'acct-local': account})
    payload = openai_agent.build_agent_input(query='Equip two new operatories.', account_id='acct-local', draft_order_id='draft-new', current_order_lines=[], conversation_history=[], last_recommendation=None, quote_state=_state())
    assert payload['account']['name'] == account['name']
    assert payload['quote_state']['quote_details']['quote_name'] == 'North clinic expansion'
    question = openai_agent._governed_prefetch_question('Equip two new operatories.', payload)
    assert 'may not exist in the Unity Catalog account snapshot' in question
    assert 'Standard' in question
    assert 'Do not infer prior orders' in question
    assert 'supplier_cost' not in json.dumps(payload['quote_state'])


def test_followup_snapshot_uses_current_approval_instead_of_only_threshold_flags():
    payload = openai_agent.build_followup_input(account_id='acct-riverfront', draft_order_id='draft-existing', draft_status='draft', draft_version=7, current_order_lines=_lines(), conversation_history=[], last_recommendation=None, quote_state=_state())
    assert payload['current_quote']['approval_required'] is False
    assert payload['quote_state']['approval']['status'] == 'approved'


@pytest.mark.parametrize('query', [
    'Prepare the saved quote for customer review',
    'Please prepare this quote for sending.',
    'Prepare quote for customer review.',
    'Create a PDF without changes',
    'Prepare the PDF without changing any prices.',
    'Update the PDF, do not change the quote.',
    "Don't change the quote. Create a PDF.",
    'Create a PDF of this quote and do not add any products.',
    'Please make a PDF of the quote as-is.',
    'Create another PDF of the same quote.',
    'Make this quote into a PDF.',
    'Create a PDF. The customer said “do not change anything”.',
    "Create a PDF and don't change prices or add care.",
    'Without making changes, prepare a PDF.',
    'Create a PDF of the existing quote options.',
    'No prices should change. Create a PDF.',
    'Avoid any change to the quote. Prepare a PDF.',
    'Do not change prices or add another scanner.',
    'Do not remove the scanner and add care.',
    'Never change the existing unit prices.',
    "Explain why the buyer said 'add another scanner'.",
    "Review the customer's “remove the scanner” request without changes.",
    'What would change if we add another scanner?',
    'Explain how to compare quote options.',
    'What if we add a scanner and remove training?',
    'Should we add a scanner and remove training?',
])
def test_readiness_document_and_hypothetical_requests_do_not_start_quote_plan(query):
    client = object.__new__(openai_agent.OpenAIAgentClient)
    client._settings = SimpleNamespace(plans_enabled=True)
    assert openai_agent._required_output_kind(query) == 'conversation'
    assert client.should_create_plan(query) is False


@pytest.mark.parametrize('query', [
    'Do not change any prices. Add another scanner.',
    "Don't change prices; add another scanner.",
    'Do not change prices, but add a scanner.',
    'Create a PDF and add another scanner.',
    'Create a PDF without changing prices and add another scanner.',
    'Prepare the saved quote for customer review and remove the scanner.',
    'Add a scanner without changing any existing unit prices.',
    'Show essential, complete, and future-ready versions.',
    'What if we add a scanner? Remove training.',
    'What if we add a scanner, but remove training.',
    'Keep two rooms and training, defer the scanner, and bring this below $75,000.',
])
def test_explicit_commercial_actions_survive_document_and_review_constraints(query):
    assert openai_agent._required_output_kind(query) == 'quote'


def test_explicit_build_and_research_intent_keep_their_contract():
    assert openai_agent._required_output_kind('Prepare a PDF.', 'build') == 'quote'
    assert openai_agent._required_output_kind('Add a scanner.', 'research') == 'conversation'

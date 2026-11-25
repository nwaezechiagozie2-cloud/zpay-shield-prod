import pytest
from backend.domain import content_hash

def test_funds_stay_locked_until_buyer_approves_and_merchant_settles(evm):
    evm.create(); evm.fund()
    assert evm.balance(evm.vault) == 1_000_000
    evm.action('settle(bytes32,address)',extra_types=['address'],extra_values=[evm.accounts[8]],succeeds=False)
    evm.delivered()
    evm.action('approve(bytes32)',sender=evm.outsider,succeeds=False)
    evm.action('approve(bytes32)',sender=evm.buyer)
    assert evm.order()[11] == 1_000_000
    assert evm.balance(evm.vault) == 1_000_000
    evm.action('settle(bytes32,address)',sender=evm.outsider,extra_types=['address'],extra_values=[evm.accounts[8]],succeeds=False)
    evm.action('settle(bytes32,address)',extra_types=['address'],extra_values=[evm.accounts[8]])
    assert evm.balance(evm.vault) == 0
    assert evm.balance(evm.accounts[8]) == 1_000_000
    evm.action('settle(bytes32,address)',extra_types=['address'],extra_values=[evm.accounts[8]],succeeds=False)

def test_expired_delivery_refunds_full_amount_permissionlessly(evm):
    evm.create(); evm.fund()
    evm.action('refundExpired(bytes32)',sender=evm.outsider,succeeds=False)
    deadline = evm.order()[6]
    evm.advance(deadline + 1)
    evm.action('markDelivered(bytes32,bytes32)',extra_types=['bytes32'],extra_values=[bytes.fromhex(content_hash('Late work')[2:])],succeeds=False)
    evm.action('refundExpired(bytes32)',sender=evm.outsider)
    assert evm.order()[10] == 4
    assert evm.balance(evm.buyer) == 1_000_000
    assert evm.balance(evm.vault) == 0
    evm.action('refundExpired(bytes32)',sender=evm.outsider,succeeds=False)

def test_inspection_timeout_releases_without_buyer_or_merchant(evm):
    evm.create(); evm.fund(); evm.delivered()
    evm.action('releaseAfterInspection(bytes32)',sender=evm.outsider,succeeds=False)
    evm.advance(evm.order()[7] + 1)
    evm.action('dispute(bytes32)',sender=evm.buyer,succeeds=False)
    evm.action('releaseAfterInspection(bytes32)',sender=evm.outsider)
    assert evm.order()[10] == 3
    assert evm.order()[11] == 1_000_000

@pytest.mark.parametrize('cancel_state',['created','funded','delivered'])
def test_merchant_cancellation_refunds_exactly_once(evm,cancel_state):
    evm.create()
    if cancel_state != 'created': evm.fund()
    if cancel_state == 'delivered': evm.delivered()
    evm.action('cancel(bytes32)',sender=evm.buyer,succeeds=False)
    evm.action('cancel(bytes32)')
    assert evm.order()[10] == 4
    assert evm.balance(evm.buyer) == (0 if cancel_state == 'created' else 1_000_000)
    evm.action('cancel(bytes32)',succeeds=False)

@pytest.mark.parametrize('second_party,buyer_bps',[('merchant',2500),('arbiter',10000)])
def test_dispute_blocks_release_and_requires_two_distinct_matching_votes(evm,second_party,buyer_bps):
    evm.create(); evm.fund(); evm.delivered()
    evm.action('dispute(bytes32)',sender=evm.outsider,succeeds=False)
    evm.action('dispute(bytes32)',sender=evm.buyer)
    evm.advance(evm.order()[7] + 1)
    evm.action('releaseAfterInspection(bytes32)',sender=evm.outsider,succeeds=False)
    evm.action('cancel(bytes32)',succeeds=False)
    for _ in range(2):
        evm.action('voteResolution(bytes32,uint256)',sender=evm.buyer,extra_types=['uint256'],extra_values=[buyer_bps])
        assert evm.order()[10] == 5
    # A different split does not overwrite the buyer's existing candidate.
    evm.action('voteResolution(bytes32,uint256)',sender=evm.merchant,extra_types=['uint256'],extra_values=[5000])
    assert evm.order()[10] == 5
    evm.action('voteResolution(bytes32,uint256)',sender=getattr(evm,second_party),extra_types=['uint256'],extra_values=[buyer_bps])
    expected_refund = 1_000_000 * buyer_bps // 10000
    assert evm.balance(evm.buyer) == expected_refund
    assert evm.order()[11] == 1_000_000 - expected_refund
    assert evm.balance(evm.vault) == 1_000_000 - expected_refund

def test_roles_must_be_distinct_and_inspection_cannot_start_before_funding(evm):
    evm.create()
    evm.action('fundOrder(bytes32)',sender=evm.merchant,succeeds=False)
    evm.action('fundOrder(bytes32)',sender=evm.arbiter,succeeds=False)
    evm.action('markDelivered(bytes32,bytes32)',extra_types=['bytes32'],extra_values=[bytes.fromhex(content_hash('Early')[2:])],succeeds=False)

def test_money_in_one_order_cannot_be_refunded_from_another(evm):
    from backend.domain import order_key
    second = order_key('other-invoice')
    evm.create(); evm.fund()
    evm.create(key=second,amount=2_000_000); evm.fund(key=second,amount=2_000_000)
    evm.action('cancel(bytes32)')
    assert evm.balance(evm.vault) == 2_000_000
    assert evm.order(second)[10] == 1

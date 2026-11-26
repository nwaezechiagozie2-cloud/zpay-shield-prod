from dataclasses import replace
import time

from eth_abi import decode
from fastapi.testclient import TestClient
import httpx
import pytest

from backend.chain import calldata
from backend.config import MAINNET_USDC, Settings
from backend.main import create_app
from backend.maya import DEPOSIT_EVENT, ROUTER, USDC_ASSET
from backend.models import MayaDeposit
from backend.zcash import shielded_receiver
from test_api import bind_evm_rpc, create_invoice, sign_in


# Public payout in MAYAChain's Ethereum source transaction 270852C4…5DDCB094.
UNIFIED = ('u1fqes5u28xg80thx7km4a8ss5cxjfumsed0dns55nhdeww2xeknaneammn7rqh3fdyaqtz4hxmc7r6lzn'
           'rmwugtv2hlhq8pahws7qy5m2zy2cpejmpgukhmhe73urllasxcmskr5exk9m0qqydqg2dd4frykeunnhwvrxy70'
           'j26ee5kau885xm2krlsr0hr7vawkeruh8xe0vc0y9ks8')
SAPLING = 'zs1tkgpu8cjevyau9wujt426zpfresrwfyurw2s8x3gkwpjmgw5znzk5shyp8wufn83qcudsetkzme'
ORCHARD_ONLY = ('u1ddnjsdcpm36r6aq79n3s68shjweksnmwtdltrh046s8m6xcws9ygyawalxx8n6hg6vegk0wh8zj'
                'nafxgh6msppjsljvyt0ynece3lvm0')
VAULT = '0x' + 'a1' * 20
TX = '0x' + 'a2' * 32
REPLACEMENT = '0x' + 'a3' * 32
OUTBOUND = 'b1' * 32
MEMO = f'=:z:{SAPLING}:900000'


@pytest.fixture
def shielded_app(tmp_path, evm, monkeypatch):
    # Use the real compiled escrow on a local EVM and mock the external settlement rail.
    monkeypatch.setattr('backend.config.MAINNET_USDC', evm.token.lower())
    state = {'router_vault': VAULT, 'memo': MEMO, 'allowance': 0, 'tx': {}, 'receipts': {},
             'events': [], 'status': {}, 'quotes': 0}

    def transport(request):
        path = request.url.path
        if path.endswith('/quote/swap'):
            state['quotes'] += 1
            assert request.url.params['from_asset'] == USDC_ASSET
            assert request.url.params['to_asset'] == 'ZEC.ZEC'
            assert request.url.params['destination'] == SAPLING
            state['quoted_amount'] = int(request.url.params['amount'])
            return httpx.Response(200, json={
                'inbound_address': VAULT, 'router': ROUTER, 'memo': state['memo'],
                'expiry': int(time.time()) + 900, 'recommended_min_amount_in': '100000000',
                'expected_amount_out': '1000000',
                'fees': {'asset': 'ZEC.ZEC', 'outbound': '1000', 'liquidity': '500'},
            })
        if path.endswith('/inbound_addresses'):
            return httpx.Response(200, json=[
                {'chain': 'ETH', 'router': ROUTER, 'address': state['router_vault'], 'halted': False},
                {'chain': 'ZEC', 'halted': False},
            ])
        if '/tx/status/' in path:
            return httpx.Response(200, json=state['status'])
        raise AssertionError(path)

    settings = replace(Settings(), mode='mainnet', chain_id=1, token=evm.token.lower(), contract=evm.vault.lower(),
                       database_url=f'sqlite:///{tmp_path}/test.db', sync_seconds=0, confirmations=1,
                       app_url='http://testserver')
    app = create_app(settings, httpx.AsyncClient(transport=httpx.MockTransport(transport)))
    bind_evm_rpc(app, evm, 1)
    actual_rpc = app.state.chain.rpc

    async def rpc(method, params):
        if method == 'eth_getTransactionByHash':
            return state['tx'].get(params[0])
        if method == 'eth_getTransactionReceipt':
            return state['receipts'].get(params[0])
        if method == 'eth_getLogs':
            assert params[0]['topics'][0] == DEPOSIT_EVENT
            return state['events']
        if method == 'eth_getBlockByNumber' and state.get('clock'):
            return {'timestamp': hex(state['clock'])}
        if method == 'eth_call' and params[0]['to'] == MAINNET_USDC:
            return hex(state['allowance'] if params[0]['data'].startswith('0xdd62ed3e') else 100_000_000)
        if method == 'eth_estimateGas':
            assert params[0]['to'] == ROUTER
            return hex(100000)
        return await actual_rpc(method, params)

    app.state.chain.rpc = rpc
    with TestClient(app) as client:
        yield app, client, state


def request_quote(client, invoice):
    return client.post(f'/api/links/{invoice["id"]}/quote', json={
        'origin_asset': USDC_ASSET, 'refund_address': 'ignored in favor of the sending wallet',
    })


def ethereum_tx(transaction, nonce=1):
    return {'from': transaction['from'], 'to': transaction['to'], 'input': transaction['data'],
            'value': '0x0', 'nonce': hex(nonce), 'type': '0x2'}


def observed(source, transaction, memo):
    return {'id': source[2:].upper(), 'chain': 'ETH', 'memo': memo, 'from_address': transaction['from'],
            'to_address': VAULT, 'coins': [{'asset': USDC_ASSET, 'amount': '1000000000'}]}


def test_receiver_decodes_and_validates():
    assert shielded_receiver(UNIFIED) == SAPLING
    assert shielded_receiver(SAPLING) == SAPLING
    with pytest.raises(ValueError, match='Sapling receiver'):
        shielded_receiver(ORCHARD_ONLY)
    with pytest.raises(ValueError, match='checksum'):
        shielded_receiver(UNIFIED[:-1] + 'q')
    with pytest.raises(ValueError):
        shielded_receiver('t1abc')


def test_instant_quote_builds_router_deposit_and_tracks_exact_shielded_payout(shielded_app, evm):
    app, client, state = shielded_app
    sign_in(client, evm)
    invoice = create_invoice(client, evm, 'instant', amount_usd='10', payout_address=UNIFIED)
    assert invoice['payout_address'] == SAPLING
    assert client.get('/api/config').json()['shielded_payouts']
    sign_in(client, evm, 1)
    public = client.get('/api/links/' + invoice['id']).json()['link']
    assert 'payout_address' not in public and 'zcash_address' not in public
    state['memo'] = MEMO.replace(SAPLING, 't1wrong')
    assert request_quote(client, invoice).status_code == 400
    state['memo'] = MEMO
    response = request_quote(client, invoice)
    assert response.status_code == 201, response.text
    session = response.json()['session']
    assert session['refund_address'] == evm.buyer.lower()
    assert session['upstream_status']['minimum_output'] == '0.009'
    path = '/api/status/' + session['deposit_address']
    assert client.get(path + '/qr.svg').status_code == 404
    assert state['quoted_amount'] == 1_000_000_000
    assert request_quote(client, invoice).json()['session']['deposit_address'] == session['deposit_address']
    prepared = client.post(path + '/transaction').json()
    assert prepared['approval']['to'] == MAINNET_USDC
    transaction = prepared['transaction']
    assert transaction['to'] == ROUTER and transaction['chainId'] == '0x1'
    vault, asset, atomic, memo, _ = decode(
        ['address', 'address', 'uint256', 'string', 'uint256'], bytes.fromhex(transaction['data'][10:]))
    assert (vault, asset, atomic, memo) == (VAULT, MAINNET_USDC, 10_000_000, MEMO)
    state['router_vault'] = evm.accounts[4].lower()
    assert client.post(path + '/transaction').status_code == 400
    state.update(router_vault=VAULT, allowance=10_000_000)
    assert client.post(path + '/transaction').json()['approval'] is None
    state['tx'][TX] = {**ethereum_tx(transaction), 'from': evm.outsider.lower()}
    assert client.post(path + '/submit', json={'tx_hash': TX}).status_code == 400
    state['tx'][TX] = ethereum_tx(transaction)
    assert client.post(path + '/submit', json={'tx_hash': TX}).json()['session']['status'] == 'KNOWN_DEPOSIT_TX'
    state['tx'][REPLACEMENT] = ethereum_tx(transaction)
    assert client.post(path + '/submit', json={'tx_hash': REPLACEMENT}).status_code == 200
    state['receipts'][REPLACEMENT] = {'status': '0x1', 'blockNumber': '0x0'}
    state['status'] = {'tx': observed(REPLACEMENT, transaction, memo), 'out_txs': [{
        'chain': 'ZEC', 'memo': 'OUT:' + REPLACEMENT[2:].upper(), 'id': OUTBOUND,
        'to_address': 't1wrong', 'coins': [{'asset': 'ZEC.ZEC', 'amount': '950000'}],
    }]}
    assert client.get(path).json()['session']['status'] == 'PROCESSING'
    state['status']['out_txs'][0]['to_address'] = SAPLING
    settled = client.get(path).json()['session']
    assert settled['status'] == 'SUCCESS' and settled['amount_out_formatted'] == '0.0095'
    assert settled['upstream_status']['destination_tx'] == OUTBOUND
    sign_in(client, evm, 3)
    assert client.get(path).status_code == 403


def test_released_escrow_claims_to_merchant_and_recovers_unsubmitted_deposit(shielded_app, evm):
    app, client, state = shielded_app
    sign_in(client, evm)
    invoice = create_invoice(client, evm, amount_usd='10', payout_address=SAPLING)
    evm.id, evm.payout = invoice['order_key'], SAPLING
    evm.create(amount=10_000_000)
    evm.fund(amount=10_000_000)
    assert request_quote(client, invoice).status_code == 400
    evm.delivered()
    evm.action('approve(bytes32)', sender=evm.buyer)
    quoted = request_quote(client, invoice)
    assert quoted.status_code == 201, quoted.text
    session = quoted.json()['session']
    path = '/api/status/' + session['deposit_address']
    assert client.post(path + '/transaction').status_code == 400
    claim = client.post(f'/api/links/{invoice["id"]}/transaction',
                        json={'action': 'claim', 'deposit_address': evm.outsider}).json()['transaction']
    assert claim['data'] == calldata('settle(bytes32,address)', ['bytes32', 'address'],
                                     [bytes.fromhex(evm.id[2:]), evm.merchant])
    evm.prepared(claim)
    assert evm.balance(evm.merchant) == 10_000_000
    transaction = client.post(path + '/transaction').json()['transaction']
    state['tx'][TX] = ethereum_tx(transaction)
    state['events'] = [{'transactionHash': TX}]
    with app.state.session_factory() as db:
        deposit = db.get(MayaDeposit, session['deposit_address'])
        deposit.expiry = int(time.time()) - 1
        state['tx'][TX]['input'] = calldata('depositWithExpiry(address,address,uint256,string,uint256)',
                                            ['address', 'address', 'uint256', 'string', 'uint256'],
                                            [VAULT, MAINNET_USDC, deposit.amount, deposit.memo, deposit.expiry])
        db.commit()
    state['clock'] = int(time.time())
    assert request_quote(client, invoice).json()['session']['status'] == 'KNOWN_DEPOSIT_TX'
    state['receipts'][TX] = {'status': '0x1', 'blockNumber': '0x0'}
    state['status'] = {'tx': observed(TX, transaction, MEMO), 'out_txs': [{
        'chain': 'ETH', 'memo': 'REFUND:' + TX[2:].upper(), 'id': OUTBOUND,
        'to_address': evm.merchant.lower(), 'coins': [{'asset': USDC_ASSET, 'amount': '980000000'}],
    }]}
    refunded = client.get(path).json()['session']
    assert refunded['status'] == 'REFUNDED'
    assert refunded['upstream_status']['settled_amount'] == '9.8'

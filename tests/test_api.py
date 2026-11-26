import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import httpx
import pytest
from fastapi.testclient import TestClient
from eth_account import Account
from eth_account.messages import encode_defunct
from backend.config import Settings
from backend.main import create_app
from backend.domain import order_key, content_hash, token_amount
from backend.models import Link, Checkout, Evidence

def sign_in(client,evm,index=0):
    address = evm.accounts[index].lower()
    challenge = client.post('/api/auth/challenge',json={'address':address}).json()
    signature = Account.sign_message(encode_defunct(text=challenge['message']),private_key=evm.tester.backend.account_keys[index]).signature.hex()
    response = client.post('/api/auth/verify',json={'nonce':challenge['nonce'],'signature':signature})
    assert response.status_code == 200, response.text
    return challenge,signature

def bind_evm_rpc(app, evm, chain_id):
    async def rpc(method, params):
        if method == 'eth_chainId':
            return hex(chain_id)
        if method == 'eth_getCode':
            return evm.tester.get_code(params[0])
        if method == 'eth_blockNumber':
            return hex(evm.tester.get_block_by_number('latest')['number'])
        if method == 'eth_call':
            tx = {**params[0], 'from': evm.merchant}
            block = params[1] if params[1] == 'latest' else int(params[1], 16)
            return evm.tester.call(tx, block_number=block)
        if method == 'eth_getBlockByNumber':
            block = params[0] if params[0] == 'latest' else int(params[0], 16)
            return {'timestamp': hex(evm.tester.get_block_by_number(block)['timestamp'])}
        raise AssertionError(method)
    app.state.chain.rpc = rpc

@pytest.fixture
def application(tmp_path,evm):
    state = {'status':'PENDING_DEPOSIT','quote':None,'counter':0,'requests':[]}
    def transport(request):
        state['requests'].append(request)
        if request.url.path.endswith('/tokens'):
            return httpx.Response(200,json=[{'assetId':'eth-usdc','symbol':'USDC','blockchain':'eth','decimals':6,'price':1,'contractAddress':evm.token},{'assetId':'nep141:usdc.tidepool-sandbox.testnet','symbol':'USDC','blockchain':'near','decimals':6,'price':1}])
        if request.url.path.endswith('/quote'):
            body=json.loads(request.content);state['quote']=body;state['counter']+=1
            address='0x'+f'{state["counter"]+100:040x}'
            return httpx.Response(200,json={'quoteRequest':body,'quote':{'depositAddress':address,'amountInFormatted':str(int(body['amount'])/1e6),'amountOutFormatted':'0.99','deadline':body['deadline']},'correlationId':'test'})
        if request.url.path.endswith('/status'):
            return httpx.Response(200,json={'status':state['status'],'swapDetails':{}})
        if request.url.path.endswith('/deposit/submit'):
            return httpx.Response(200,json={'status':state['status']})
        return httpx.Response(200)
    upstream=httpx.AsyncClient(transport=httpx.MockTransport(transport))
    settings=replace(Settings(),database_url=f'sqlite:///{tmp_path}/test.db',contract=evm.vault.lower(),token=evm.token.lower(),sync_seconds=0,confirmations=1,app_url='http://testserver')
    application=create_app(settings,upstream)
    bind_evm_rpc(application, evm, 11155111)
    with TestClient(application) as client:
        yield application,client,state

def create_invoice(client,evm,mode='escrow',**overrides):
    payload={'title':'Design milestone','amount_usd':'1.00','payout_address':evm.payout,'mode':mode,'arbiter':evm.arbiter.lower(),**overrides}
    response=client.post('/api/links',json=payload)
    assert response.status_code==201,response.text
    return response.json()['link']

def test_auth_requires_real_signature_and_consumes_nonce(application,evm):
    app,client,_=application
    assert client.get('/api/links').status_code==401
    challenge,signature=sign_in(client,evm)
    assert client.post('/api/auth/verify',json={'nonce':challenge['nonce'],'signature':signature}).status_code==401
    assert client.get('/api/auth/me').json()['address']==evm.merchant.lower()
    client.post('/api/auth/logout')
    assert client.get('/api/links').status_code==401

def test_dashboard_and_evidence_are_isolated_by_wallet(application,evm):
    app,client,_=application;sign_in(client,evm)
    link=create_invoice(client,evm)
    assert client.get('/api/links').json()['stats']['links']==1
    sign_in(client,evm,3)
    assert client.get('/api/links').json()['links']==[]
    assert client.get(f'/api/links/{link["id"]}').status_code==200
    assert client.get(f'/api/links/{link["id"]}/evidence').status_code==403
    assert client.patch(f'/api/links/{link["id"]}/arbiter',json={'address':evm.accounts[4]}).status_code==403

def test_draft_supports_one_wallet_but_chain_requires_distinct_parties(application,evm):
    app,client,_=application;sign_in(client,evm)
    link=create_invoice(client,evm,arbiter=None)
    assert link['state']=='CREATED' and not link['onchain']
    response=client.post(f'/api/links/{link["id"]}/transaction',json={'action':'create'})
    assert response.status_code==400 and 'arbiter' in response.json()['detail'].lower()

def test_full_api_escrow_flow_tracks_confirmed_contract_state(application,evm):
    app,client,state=application;sign_in(client,evm)
    link=create_invoice(client,evm);evm.id=link['order_key']
    tx=client.post(f'/api/links/{link["id"]}/transaction',json={'action':'create'}).json()
    evm.prepared(tx['transaction'])
    synced=client.post(f'/api/links/{link["id"]}/sync').json()['link']
    assert synced['onchain'] and synced['state']=='CREATED'
    sign_in(client,evm,1)
    evm.send(evm.merchant,evm.token,'mint(address,uint256)',['address','uint256'],[evm.buyer,1_000_000])
    prepared=client.post(f'/api/links/{link["id"]}/transaction',json={'action':'fund'}).json()
    assert prepared['approval']
    evm.prepared(prepared['approval']);evm.prepared(prepared['transaction'])
    assert client.post(f'/api/links/{link["id"]}/sync').json()['link']['state']=='FUNDED'
    sign_in(client,evm)
    delivered=client.post(f'/api/links/{link["id"]}/transaction',json={'action':'deliver','proof':'Delivered work'}).json()
    evm.prepared(delivered['transaction'])
    assert client.post(f'/api/links/{link["id"]}/evidence',json={'kind':'delivery','content':'Different proof'}).status_code==400
    assert client.post(f'/api/links/{link["id"]}/evidence',json={'kind':'delivery','content':'Delivered work'}).status_code==201
    sign_in(client,evm,1)
    approve=client.post(f'/api/links/{link["id"]}/transaction',json={'action':'approve'}).json()
    evm.prepared(approve['transaction'])
    assert client.post(f'/api/links/{link["id"]}/sync').json()['link']['state']=='RELEASED'
    assert evm.balance(evm.vault)==1_000_000
    sign_in(client,evm)
    response=client.post(f'/api/links/{link["id"]}/quote',json={'origin_asset':'eth-usdc','refund_address':evm.merchant})
    assert response.status_code==201,response.text
    quote=response.json()['session']
    assert state['quote']['refundTo']==evm.merchant.lower()
    settle=client.post(f'/api/links/{link["id"]}/transaction',json={'action':'settle','deposit_address':quote['deposit_address']})
    assert settle.status_code==200,settle.text
    evm.prepared(settle.json()['transaction'])
    assert evm.balance(evm.vault)==0
    assert evm.balance(quote['deposit_address'])==1_000_000

def test_instant_quote_cannot_override_merchant_destination_or_be_read_by_another_buyer(application,evm):
    app,client,state=application;sign_in(client,evm)
    link=create_invoice(client,evm,mode='instant')
    quote=client.post(f'/api/links/{link["id"]}/quote',json={'origin_asset':'eth-usdc','refund_address':evm.merchant,'destinationAsset':'attacker-token'}).json()['session']
    assert state['quote']['recipient']==evm.payout
    assert state['quote']['destinationAsset']=='nep141:usdc.tidepool-sandbox.testnet'
    qr=client.get('/api/status/'+quote['deposit_address']+'/qr.svg')
    assert qr.status_code==200 and '<svg' in qr.text
    sign_in(client,evm,3)
    assert client.get('/api/status/'+quote['deposit_address']).status_code==403
    assert client.get('/api/status/'+quote['deposit_address']+'/qr.svg').status_code==403

def test_cross_origin_mutations_and_private_webhook_addresses_are_rejected(application,evm):
    app,client,_=application;sign_in(client,evm)
    assert client.post('/api/auth/logout',headers={'Origin':'https://attacker.invalid'}).status_code==403
    assert client.post('/api/links',json={'title':'Test','amount_usd':'1','payout_address':evm.payout,'webhook_url':'https://127.0.0.1/sink'}).status_code==400

def test_expired_settlement_quote_cannot_be_sent(application,evm):
    app,client,state=application;sign_in(client,evm)
    link=create_invoice(client,evm);evm.id=link['order_key'];evm.create();evm.fund();evm.delivered();evm.action('approve(bytes32)',sender=evm.buyer)
    client.post(f'/api/links/{link["id"]}/sync')
    quoted=client.post(f'/api/links/{link["id"]}/quote',json={'origin_asset':'eth-usdc','refund_address':evm.merchant}).json()['session']
    with app.state.session_factory() as db:
        session=db.get(Checkout,quoted['deposit_address']);session.deadline=(datetime.now(timezone.utc)-timedelta(minutes=1)).isoformat();db.commit()
    assert client.post(f'/api/links/{link["id"]}/transaction',json={'action':'settle','deposit_address':quoted['deposit_address']}).status_code==400

def test_currency_conversion_uses_decimal_and_rounds_up_without_dust():
    assert token_amount('2','0.999585',6)==('2010000','2.01')
    assert token_amount('2','1906.93',18)==('1049000000000000','0.001049')

def test_csv_neutralizes_spreadsheet_formulas(application,evm):
    app,client,_=application;sign_in(client,evm)
    link=create_invoice(client,evm,mode='instant',title='=HYPERLINK("https://bad.invalid")')
    client.post(f'/api/links/{link["id"]}/quote',json={'origin_asset':'eth-usdc','refund_address':evm.merchant})
    export=client.get('/api/ledger.csv')
    assert "'=HYPERLINK" in export.text

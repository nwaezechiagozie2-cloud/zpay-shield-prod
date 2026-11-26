import json
from decimal import Decimal
from eth_abi import encode, decode
from eth_utils import keccak
from .config import ROOT
from .domain import ESCROW_STATES, ZERO_ADDRESS, order_key, payout_hash

ORDER_TYPES = ['address', 'address', 'address', 'uint256', 'uint256', 'uint256', 'uint256', 'uint256', 'bytes32', 'bytes32', 'uint8', 'uint256', 'uint256', 'address']

def calldata(signature, types=(), values=()):
    return '0x' + (keccak(text=signature)[:4] + encode(types, values)).hex()

def artifact():
    path = ROOT / 'artifacts' / 'ZPayEscrow.json'
    if not path.exists():
        raise ValueError('Compile the escrow contract first: npm run compile.')
    return json.loads(path.read_text())

class Chain:
    def __init__(self, settings, client):
        self.settings = settings
        self.client = client

    async def rpc(self, method, params):
        response = await self.client.post(self.settings.rpc_url, json={'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params})
        response.raise_for_status()
        data = response.json()
        if data.get('error'):
            raise ValueError(data['error'].get('message', 'Ethereum RPC error.'))
        if 'result' not in data:
            raise ValueError('Invalid Ethereum RPC response.')
        return data['result']

    async def call(self, target, data, block='latest'):
        return await self.rpc('eth_call', [{'to': target, 'data': data}, block])

    async def verify_contract(self):
        settings = self.settings
        if not settings.contract or not settings.token:
            raise ValueError('Escrow deployment is not configured. Deploy with your wallet, then set ESCROW_CONTRACT_ADDRESS.')
        if int(await self.rpc('eth_chainId', []), 16) != settings.chain_id:
            raise ValueError(f'RPC must connect to {settings.chain_name}.')
        code = await self.rpc('eth_getCode', [settings.contract, 'latest'])
        if code.lower() != artifact()['deployedBytecode'].lower():
            raise ValueError('Configured escrow bytecode does not match this reviewed source.')
        token_result = await self.call(settings.contract, calldata('token()'))
        token = decode(['address'], bytes.fromhex(token_result[2:]))[0].lower()
        if token != settings.token:
            raise ValueError('Escrow token does not match configured token.')
        decimal_result = await self.call(token, calldata('decimals()'))
        if int(decimal_result, 16) != 6:
            raise ValueError('Escrow requires a 6-decimal USDC token.')

    async def read_order(self, link):
        await self.verify_contract()
        latest = int(await self.rpc('eth_blockNumber', []), 16)
        block = hex(max(0, latest - self.settings.confirmations + 1))
        result = await self.call(self.settings.contract, calldata('getOrder(bytes32)', ['bytes32'], [bytes.fromhex(order_key(link.id)[2:])]), block)
        values = decode(ORDER_TYPES, bytes.fromhex(result[2:]))
        if values[0].lower() == ZERO_ADDRESS:
            return None
        expected = [link.merchant, link.arbiter, int(Decimal(link.amount_usd) * 10**6), link.delivery_seconds, link.inspection_seconds, payout_hash(link.payout_address)]
        actual = [values[0].lower(), values[2].lower(), values[3], values[4], values[5], '0x' + values[8].hex()]
        if actual != expected:
            raise ValueError('On-chain order terms do not match this invoice.')
        return {
            'state': ESCROW_STATES[values[10]], 'buyer': None if values[1].lower() == ZERO_ADDRESS else values[1].lower(),
            'delivery_deadline': values[6] or None, 'inspection_deadline': values[7] or None,
            'delivery_hash': '0x' + values[9].hex(), 'merchant_claim': str(values[11]),
            'buyer_refund': str(values[12]), 'settlement_deposit': values[13].lower(),
        }

    async def network_time(self, block_number='latest'):
        block = await self.rpc('eth_getBlockByNumber', [block_number, False])
        return int(block['timestamp'], 16)

    async def prepare(self, link, action, actor, now):
        from .domain import escrow_actions, content_hash
        if action.action not in escrow_actions(link, actor, now, self.settings.mode == 'mainnet'):
            raise ValueError('This action is not available for this wallet and escrow state.')
        key = bytes.fromhex(order_key(link.id)[2:])
        args = [key]
        types = ['bytes32']
        functions = {
            'fund': 'fundOrder(bytes32)', 'approve': 'approve(bytes32)', 'release': 'releaseAfterInspection(bytes32)',
            'refund': 'refundExpired(bytes32)', 'cancel': 'cancel(bytes32)', 'dispute': 'dispute(bytes32)',
        }
        if action.action == 'create':
            if not link.arbiter or link.arbiter == actor:
                raise ValueError('Add a distinct arbiter address before creating an on-chain order.')
            functions['create'] = 'createOrder(bytes32,uint256,address,uint256,uint256,bytes32)'
            types += ['uint256', 'address', 'uint256', 'uint256', 'bytes32']
            args += [int(Decimal(link.amount_usd) * 10**6), link.arbiter, link.delivery_seconds, link.inspection_seconds, bytes.fromhex(payout_hash(link.payout_address)[2:])]
        elif action.action == 'deliver':
            if not action.proof.strip():
                raise ValueError('Add delivery evidence before signing.')
            functions['deliver'] = 'markDelivered(bytes32,bytes32)'
            types += ['bytes32']; args += [bytes.fromhex(content_hash(action.proof)[2:])]
        elif action.action == 'vote':
            functions['vote'] = 'voteResolution(bytes32,uint256)'
            types += ['uint256']; args += [action.buyer_bps]
        elif action.action in {'settle', 'claim'}:
            functions[action.action] = 'settle(bytes32,address)'
            types += ['address']; args += [actor if action.action == 'claim' else action.deposit_address]
        tx = {'from': actor, 'to': self.settings.contract, 'data': calldata(functions[action.action], types, args), 'value': '0x0', 'chainId': hex(self.settings.chain_id)}
        approval = None
        if action.action == 'fund':
            amount = int(Decimal(link.amount_usd) * 10**6)
            allowance_result = await self.call(self.settings.token, calldata('allowance(address,address)', ['address', 'address'], [actor, self.settings.contract]))
            if int(allowance_result, 16) < amount:
                approval = {'from': actor, 'to': self.settings.token, 'data': calldata('approve(address,uint256)', ['address', 'uint256'], [self.settings.contract, amount]), 'value': '0x0', 'chainId': hex(self.settings.chain_id)}
        return {'transaction': tx, 'approval': approval, 'action': action.action}

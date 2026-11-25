import json
from pathlib import Path
from decimal import Decimal
import pytest
from eth_tester import EthereumTester
from eth_abi import encode, decode
from backend.chain import calldata, ORDER_TYPES
from backend.domain import order_key, payout_hash, content_hash

ROOT = Path(__file__).resolve().parent.parent

class EVM:
    def __init__(self):
        self.tester = EthereumTester()
        self.accounts = self.tester.get_accounts()
        self.merchant, self.buyer, self.arbiter, self.outsider = self.accounts[:4]
        self.token_artifact = json.loads((ROOT / 'artifacts' / 'TestToken.json').read_text())
        self.artifact = json.loads((ROOT / 'artifacts' / 'ZPayEscrow.json').read_text())
        self.token = self.deploy(self.token_artifact['bytecode'])
        self.vault = self.deploy(self.artifact['bytecode'] + encode(['address'], [self.token]).hex())
        self.id = order_key('test-invoice')
        self.payout = 'merchant.testnet'

    def deploy(self, data):
        tx = self.tester.send_transaction({'from': self.merchant, 'data': data, 'gas': 8_000_000})
        receipt = self.tester.get_transaction_receipt(tx)
        assert receipt['status'] == 1
        return receipt['contract_address']

    def send(self, sender, target, signature, types=(), values=(), succeeds=True):
        tx = self.tester.send_transaction({'from': sender, 'to': target, 'data': calldata(signature, types, values), 'gas': 2_000_000})
        receipt = self.tester.get_transaction_receipt(tx)
        assert receipt['status'] == int(succeeds), f'{signature}: expected success={succeeds}'
        return tx

    def prepared(self, tx):
        fields = {'from': tx['from'], 'to': tx['to'], 'data': tx['data'], 'gas': 2_000_000}
        receipt = self.tester.get_transaction_receipt(self.tester.send_transaction(fields))
        assert receipt['status'] == 1

    def create(self, key=None, amount=1_000_000, delivery=604800, inspection=172800):
        self.send(self.merchant, self.vault, 'createOrder(bytes32,uint256,address,uint256,uint256,bytes32)',
                  ['bytes32','uint256','address','uint256','uint256','bytes32'],
                  [bytes.fromhex((key or self.id)[2:]), amount, self.arbiter, delivery, inspection, bytes.fromhex(payout_hash(self.payout)[2:])])

    def fund(self, key=None, amount=1_000_000):
        self.send(self.merchant, self.token, 'mint(address,uint256)', ['address','uint256'], [self.buyer,amount])
        self.send(self.buyer, self.token, 'approve(address,uint256)', ['address','uint256'], [self.vault,amount])
        self.send(self.buyer, self.vault, 'fundOrder(bytes32)', ['bytes32'], [bytes.fromhex((key or self.id)[2:])])

    def action(self, signature, sender=None, extra_types=(), extra_values=(), succeeds=True, key=None):
        return self.send(sender or self.merchant, self.vault, signature, ['bytes32',*extra_types], [bytes.fromhex((key or self.id)[2:]),*extra_values], succeeds)

    def order(self, key=None):
        result = self.tester.call({'from': self.merchant, 'to': self.vault, 'data': calldata('getOrder(bytes32)', ['bytes32'], [bytes.fromhex((key or self.id)[2:])])})
        return decode(ORDER_TYPES,bytes.fromhex(result[2:]))

    def balance(self, address):
        result = self.tester.call({'from': self.merchant,'to':self.token,'data':calldata('balanceOf(address)', ['address'], [address])})
        return int(result,16)

    def delivered(self):
        self.action('markDelivered(bytes32,bytes32)',extra_types=['bytes32'],extra_values=[bytes.fromhex(content_hash('Delivered work')[2:])])

    def advance(self, timestamp):
        self.tester.time_travel(timestamp)
        self.tester.mine_block()

@pytest.fixture
def evm():
    return EVM()

from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
import re
import secrets
import time

from eth_utils import keccak
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError

from .chain import calldata
from .config import MAINNET_USDC
from .domain import evm_address, TERMINAL_SWAP_STATES
from .models import Checkout, MayaDeposit, MayaActiveCheckout, timestamp


USDC_ASSET = 'ETH.USDC-0x' + MAINNET_USDC[2:].upper()
ZEC_ASSET = 'ZEC.ZEC'
ROUTER = '0xe3985e6b61b814f7cdb188766562ba71b446b46d'
DEPOSIT_EVENT = '0x' + keccak(text='Deposit(address,address,uint256,string)').hex()
TX_HASH = re.compile(r'(?:0x)?([0-9a-fA-F]{64})')
MIN_QUOTE_SECONDS = 60
QUOTE_SECONDS = 600


def tx_id(value):
    match = TX_HASH.fullmatch(value)
    if not match or int(match[1], 16) == 0:
        raise ValueError('Enter a valid transaction hash.')
    return match[1].lower()


def integer(value):
    if not re.fullmatch(r'[0-9]{1,24}', str(value)):
        raise ValueError('MAYAChain returned an invalid numeric field.')
    return int(value)


def display_amount(amount):
    # MAYAChain uses eight decimals for both ZEC and reported USDC amounts.
    return format(Decimal(amount) / 10**8, 'f')


class Maya:
    def __init__(self, settings, client, chain):
        self.settings, self.client, self.chain = settings, client, chain

    async def request(self, path, **params):
        response = await self.client.get(self.settings.maya_node + '/mayachain/' + path, params=params)
        if path.startswith('tx/status/') and response.status_code == 404:
            return {}
        response.raise_for_status()
        try:
            data = response.json()
        except ValueError:
            raise ValueError('MAYAChain returned invalid JSON.') from None
        if isinstance(data, dict) and data.get('error'):
            raise ValueError('MAYAChain declined the request. Check the payout address and amount, or retry.')
        return data

    async def inbound(self):
        entries = await self.request('inbound_addresses')
        if not isinstance(entries, list):
            raise ValueError('MAYAChain returned invalid inbound addresses.')
        eth = next((entry for entry in entries if entry.get('chain') == 'ETH'), {})
        zcash = next((entry for entry in entries if entry.get('chain') == 'ZEC'), {})
        if eth.get('halted') is not False or zcash.get('halted') is not False or eth.get('router', '').lower() != ROUTER:
            raise ValueError('MAYAChain’s Ethereum or Zcash route is unavailable.')
        if eth.get('global_trading_paused') or eth.get('chain_trading_paused') or zcash.get('chain_trading_paused'):
            raise ValueError('MAYAChain trading is paused.')
        return evm_address(eth.get('address', ''))

    async def recover_deposit(self, db, checkout):
        deposit = db.get(MayaDeposit, checkout.deposit_address)
        if deposit.expiry > int(time.time()):
            return
        if deposit.source_tx and await self.chain.rpc('eth_getTransactionReceipt', [deposit.source_tx]):
            return
        latest = int(await self.chain.rpc('eth_blockNumber', []), 16)
        confirmed = max(0, latest - self.settings.confirmations + 1)
        if deposit.expiry > await self.chain.network_time(hex(confirmed)):
            return
        # Recover deposits confirmed while the browser was offline before allowing a new quote.
        first, last = deposit.first_block, confirmed
        while last - first > 75:
            middle = (first + last) // 2
            if await self.chain.network_time(hex(middle)) < deposit.expiry:
                first = middle
            else:
                last = middle
        logs = await self.chain.rpc('eth_getLogs', [{
            'fromBlock': hex(deposit.first_block), 'toBlock': hex(last), 'address': ROUTER,
            'topics': [DEPOSIT_EVENT, '0x' + deposit.vault[2:].zfill(64), '0x' + MAINNET_USDC[2:].zfill(64)],
        }])
        for event in logs:
            tx = await self.chain.rpc('eth_getTransactionByHash', [event['transactionHash']])
            if self.matches(checkout, deposit, tx):
                await self.attach(db, checkout, deposit, event['transactionHash'])
                return
        self.update_status(db, checkout, 'FAILED')
        db.commit()

    async def create_quote(self, db, link, actor, amount, purpose, prior_id=None):
        refund = evm_address(actor)
        if int(await self.chain.rpc('eth_chainId', []), 16) != 1:
            raise ValueError('Shielded ZEC payments require an Ethereum mainnet RPC.')
        receiver = link.payout_address
        quote_params = {'from_asset': USDC_ASSET, 'to_asset': ZEC_ASSET, 'amount': amount * 100,
                        'destination': receiver, 'tolerance_bps': 300}
        data = await self.request('quote/swap', **quote_params)
        if not isinstance(data, dict):
            raise ValueError('MAYAChain returned an invalid swap quote.')
        vault = await self.inbound()
        if evm_address(data.get('inbound_address', '')) != vault or data.get('router', '').lower() != ROUTER:
            raise ValueError('The quoted vault does not match the current MAYAChain router and vault.')
        memo = data.get('memo', '')
        match = re.fullmatch(r'(?:=|SWAP):(?:z|ZEC\.ZEC):' + re.escape(receiver) + r':([1-9][0-9]{0,20})', memo)
        if not match:
            raise ValueError('MAYAChain did not quote the committed Sapling receiver with a minimum output.')
        minimum_input = integer(data.get('recommended_min_amount_in'))
        if amount * 100 < minimum_input:
            minimum_usdc = format(Decimal((minimum_input + 99) // 100) / 10**6, 'f')
            raise ValueError(f'This quote requires at least {minimum_usdc} USDC.')
        out, minimum = integer(data.get('expected_amount_out')), int(match[1])
        if not 0 < minimum <= out:
            raise ValueError('MAYAChain returned an invalid minimum output.')
        now = int(time.time())
        expiry = min(integer(data.get('expiry')), now + QUOTE_SECONDS)
        if expiry <= now + MIN_QUOTE_SECONDS:
            raise ValueError('The MAYAChain quote expired. Request another quote.')
        fees = data.get('fees', {})
        if fees.get('asset') != ZEC_ASSET:
            raise ValueError('MAYAChain returned an invalid fee asset.')
        summary = {'minimum_output': display_amount(minimum), 'outbound_fee': display_amount(integer(fees.get('outbound'))),
                   'liquidity_fee': display_amount(integer(fees.get('liquidity')))}
        checkout = Checkout(deposit_address='maya_' + secrets.token_hex(16), link_id=link.id,
                            owner=actor, origin_asset=USDC_ASSET, origin_symbol='USDC', origin_blockchain='eth',
                            destination_asset=ZEC_ASSET, amount_in_formatted=format(Decimal(amount) / 10**6, 'f'),
                            amount_out_formatted=display_amount(out), deadline=datetime.fromtimestamp(expiry, timezone.utc).isoformat(),
                            refund_address=refund, purpose=purpose, raw_status=json.dumps(summary))
        deposit_key = sha256(json.dumps([actor, vault, amount, memo, expiry]).encode()).hexdigest()
        first_block = int(await self.chain.rpc('eth_blockNumber', []), 16)
        db.add(checkout)
        try:
            db.flush()
            db.add(MayaDeposit(checkout_id=checkout.deposit_address, vault=vault, memo=memo, receiver=receiver,
                               amount=amount, expiry=expiry, deposit_key=deposit_key, first_block=first_block))
            if prior_id:
                changed = db.execute(update(MayaActiveCheckout).where(
                    MayaActiveCheckout.link_id == link.id, MayaActiveCheckout.owner == actor,
                    MayaActiveCheckout.checkout_id == prior_id).values(checkout_id=checkout.deposit_address))
                if changed.rowcount != 1:
                    raise ValueError('A quote was created concurrently. Refresh to recover it.')
            else:
                db.add(MayaActiveCheckout(link_id=link.id, owner=actor, checkout_id=checkout.deposit_address))
            db.commit()
        except IntegrityError:
            db.rollback()
            raise ValueError('An identical quote was just created. Use that quote or retry in a moment.') from None
        return checkout

    def deposit_data(self, deposit):
        return calldata('depositWithExpiry(address,address,uint256,string,uint256)',
                        ['address', 'address', 'uint256', 'string', 'uint256'],
                        [deposit.vault, MAINNET_USDC, deposit.amount, deposit.memo, deposit.expiry])

    def matches(self, checkout, deposit, tx):
        if not tx or tx.get('type') not in {'0x0', '0x2'}:
            return False
        return (tx.get('from', '').lower(), (tx.get('to') or '').lower(), tx.get('input', '').lower(),
                tx.get('value')) == (checkout.owner, ROUTER, self.deposit_data(deposit).lower(), '0x0')

    async def prepare(self, checkout, deposit):
        if checkout.status != 'PENDING_DEPOSIT' or deposit.source_tx:
            raise ValueError('This checkout already has a deposit transaction.')
        if int(await self.chain.rpc('eth_chainId', []), 16) != 1:
            raise ValueError('Shielded ZEC payments require an Ethereum mainnet RPC.')
        if deposit.expiry <= max(int(time.time()), await self.chain.network_time()) + MIN_QUOTE_SECONDS:
            raise ValueError('The MAYAChain quote expired. Request another quote.')
        if await self.inbound() != deposit.vault:
            raise ValueError('The MAYAChain vault rotated. Request another quote.')
        if await self.chain.rpc('eth_getCode', [checkout.owner, 'latest']) != '0x':
            raise ValueError('Use a standard Ethereum wallet account for the MAYAChain deposit.')
        amount = await self.chain.call(MAINNET_USDC, calldata('balanceOf(address)', ['address'], [checkout.owner]))
        if int(amount, 16) < deposit.amount:
            raise ValueError('This wallet needs more Ethereum mainnet USDC.')
        allowance = await self.chain.call(MAINNET_USDC, calldata('allowance(address,address)', ['address', 'address'],
                                                               [checkout.owner, ROUTER]))
        tx = {'from': checkout.owner, 'value': '0x0', 'chainId': '0x1'}
        transaction = {**tx, 'to': ROUTER, 'data': self.deposit_data(deposit), 'type': '0x2'}
        approval = None
        if int(allowance, 16) < deposit.amount:
            approval = {**tx, 'to': MAINNET_USDC, 'data': calldata('approve(address,uint256)', ['address', 'uint256'],
                                                                   [ROUTER, deposit.amount])}
        else:
            await self.chain.rpc('eth_estimateGas', [{key: value for key, value in transaction.items() if key != 'chainId'}])
        return {'approval': approval, 'transaction': transaction}

    async def attach(self, db, checkout, deposit, tx_hash):
        source_tx = '0x' + tx_id(tx_hash)
        if deposit.source_tx == source_tx:
            return
        tx = await self.chain.rpc('eth_getTransactionByHash', [source_tx])
        if not tx:
            raise ValueError('Your transaction is not visible on Ethereum yet. Retry with the same hash.')
        if not self.matches(checkout, deposit, tx):
            raise ValueError('This transaction does not match the quoted MAYAChain deposit.')
        nonce = int(tx['nonce'], 16)
        previous = deposit.source_tx
        if previous and (checkout.status != 'KNOWN_DEPOSIT_TX' or deposit.source_nonce != nonce
                         or await self.chain.rpc('eth_getTransactionReceipt', [previous])):
            raise ValueError('A different deposit transaction is already tracked for this quote.')
        try:
            changed = db.execute(update(MayaDeposit).where(MayaDeposit.checkout_id == checkout.deposit_address,
                                                           MayaDeposit.source_tx == previous)
                                 .values(source_tx=source_tx, source_nonce=nonce))
            if changed.rowcount != 1:
                db.refresh(deposit)
                if deposit.source_tx != source_tx:
                    raise ValueError('A different deposit transaction is already tracked for this quote.')
            self.update_status(db, checkout, 'KNOWN_DEPOSIT_TX')
            db.commit()
        except IntegrityError:
            db.rollback()
            raise ValueError('This transaction is already tracked for another quote.') from None

    async def poll(self, db, checkout, deposit):
        if not deposit.source_tx or checkout.status in TERMINAL_SWAP_STATES:
            return
        receipt = await self.chain.rpc('eth_getTransactionReceipt', [deposit.source_tx])
        if not receipt:
            return
        block = int(await self.chain.rpc('eth_blockNumber', []), 16)
        if block - int(receipt['blockNumber'], 16) + 1 < self.settings.confirmations:
            return
        if int(receipt['status'], 16) != 1:
            self.update_status(db, checkout, 'FAILED')
            return
        tx_hash = tx_id(deposit.source_tx)
        data = await self.request('tx/status/' + tx_hash.upper())
        self.update_status(db, checkout, 'PROCESSING')
        if checkout.status in TERMINAL_SWAP_STATES or not isinstance(data, dict):
            return
        observed = data.get('tx') or {}
        if (observed.get('id', '').lower(), observed.get('chain'), observed.get('memo'),
                observed.get('from_address', '').lower(), observed.get('to_address', '').lower()) != (
                tx_hash, 'ETH', deposit.memo, checkout.owner, deposit.vault):
            return
        if not any(coin.get('asset', '').upper() == USDC_ASSET.upper() and integer(coin.get('amount')) == deposit.amount * 100
                   for coin in observed.get('coins', [])):
            return
        allowed = {('ZEC', ZEC_ASSET, deposit.receiver, 'OUT'): 'SUCCESS',
                   ('ETH', USDC_ASSET.upper(), checkout.refund_address, 'REFUND'): 'REFUNDED'}
        for outbound in data.get('out_txs') or []:
            memo = outbound.get('memo', '').lower()
            kind, _, source = memo.partition(':')
            if source != tx_hash:
                continue
            for coin in outbound.get('coins', []):
                key = (outbound.get('chain'), coin.get('asset', '').upper(),
                       outbound.get('to_address', '').lower(), kind.upper())
                status = allowed.get(key)
                if not status:
                    continue
                amount = integer(coin.get('amount'))
                if not amount:
                    continue
                summary = json.loads(checkout.raw_status)
                try:
                    summary['destination_tx'] = tx_id(outbound.get('id', ''))
                except ValueError:
                    continue
                summary['settled_amount'] = display_amount(amount)
                fields = {'raw_status': json.dumps(summary)}
                if status == 'SUCCESS':
                    fields['amount_out_formatted'] = display_amount(amount)
                self.update_status(db, checkout, status, **fields)
                return

    def update_status(self, db, checkout, status, **fields):
        if checkout.status == status:
            return
        db.execute(update(Checkout).where(Checkout.deposit_address == checkout.deposit_address,
                                         Checkout.status.not_in(TERMINAL_SWAP_STATES))
                   .values(status=status, updated_at=timestamp(), **fields))
        db.refresh(checkout)

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import time
from .domain import token_amount, validate_refund, SWAP_STATES
from .models import Checkout, timestamp

class Swap:
    def __init__(self, settings, client):
        self.settings, self.client = settings, client
        self.cache = None
        self.cache_until = 0

    async def request(self, method, path, **kwargs):
        headers = {'X-API-Key': self.settings.api_key} if self.settings.api_key else {}
        response = await self.client.request(method, self.settings.upstream + path, headers=headers, **kwargs)
        try:
            data = response.json()
        except ValueError:
            raise ValueError('Swap provider returned an invalid response.') from None
        if not response.is_success:
            message = data.get('message', data.get('error', 'Swap provider rejected the request.'))
            raise ValueError(f'Swap provider HTTP {response.status_code}: {str(message)[:400]}')
        return data

    async def tokens(self):
        if self.cache and self.cache_until > time.monotonic():
            return self.cache
        raw = await self.request('GET', '/tokens')
        if not isinstance(raw, list):
            raise ValueError('Provider token list is invalid.')
        tokens = []
        for item in raw:
            try:
                price = Decimal(str(item.get('price', 0)))
                decimals = int(item['decimals'])
                if price.is_finite() and price > 0 and 0 <= decimals <= 24 and item.get('assetId'):
                    tokens.append({**item, 'price': str(price), 'decimals': decimals})
            except (ValueError, KeyError, ArithmeticError):
                continue
        if not tokens:
            raise ValueError('No priced tokens are available.')
        self.cache, self.cache_until = tokens, time.monotonic() + 30
        return tokens

    async def create_quote(self, db, link, actor, origin_asset, refund, purpose='instant'):
        tokens = await self.tokens()
        token = next((t for t in tokens if t['assetId'] == origin_asset), None)
        if not token:
            raise ValueError('Choose an asset from the live token list.')
        refund = validate_refund(refund, token['blockchain'])
        if purpose == 'escrow':
            if actor != link.merchant or link.state != 'RELEASED' or int(link.merchant_claim) <= 0:
                raise ValueError('Only the merchant can settle a released claim.')
            if token.get('contractAddress', '').lower() != self.settings.token or token['blockchain'] != 'eth' or token['decimals'] != 6:
                raise ValueError('Settlement must use the exact escrow token on Ethereum Sepolia.')
            atomic = link.merchant_claim
            formatted = format(Decimal(atomic) / 10**6, 'f')
            refund = link.merchant
        else:
            if link.mode != 'instant':
                raise ValueError('Escrow orders must be funded through the escrow contract.')
            atomic, formatted = token_amount(link.amount_usd, token['price'], token['decimals'])
        destination = 'nep141:wnear.tidepool-sandbox.testnet' if origin_asset == 'nep141:usdc.tidepool-sandbox.testnet' else 'nep141:usdc.tidepool-sandbox.testnet'
        deadline = (datetime.now(timezone.utc) + timedelta(minutes=15)).isoformat()
        payload = {
            'dry': False, 'swapType': 'EXACT_INPUT', 'slippageTolerance': 150,
            'originAsset': origin_asset, 'depositType': 'ORIGIN_CHAIN', 'destinationAsset': destination,
            'amount': atomic, 'refundTo': refund, 'refundType': 'ORIGIN_CHAIN',
            'recipient': link.payout_address, 'recipientType': 'DESTINATION_CHAIN', 'deadline': deadline,
        }
        if self.settings.fee_recipient:
            payload['appFees'] = [{'recipient': self.settings.fee_recipient, 'fee': self.settings.fee_bps}]
        data = await self.request('POST', '/quote', json=payload)
        quote = data.get('quote', {})
        deposit = quote.get('depositAddress')
        if not deposit:
            raise ValueError('Provider did not create a deposit address.')
        echoed = data.get('quoteRequest', {})
        for field in ('recipient', 'destinationAsset', 'originAsset', 'refundTo', 'amount'):
            if str(echoed.get(field, '')) != str(payload[field]):
                raise ValueError('Quote destination or amount does not match the requested payment.')
        status = await self.request('GET', '/status', params={'depositAddress': deposit})
        if status.get('status') not in SWAP_STATES:
            raise ValueError('Provider returned an unknown settlement status.')
        # Do not replace an existing deposit and silently reset its owner or status.
        if db.get(Checkout, deposit):
            raise ValueError('Provider reused a deposit address. Request a new quote.')
        session = Checkout(
            deposit_address=deposit, link_id=link.id, owner=actor, origin_asset=origin_asset,
            origin_symbol=token['symbol'], origin_blockchain=token['blockchain'], destination_asset=destination,
            amount_in_formatted=quote.get('amountInFormatted', formatted), amount_out_formatted=quote.get('amountOutFormatted', '0'),
            deadline=quote.get('deadline', deadline), refund_address=refund, status=status['status'],
            correlation_id=data.get('correlationId'), purpose=purpose, raw_status=json.dumps(status),
        )
        db.add(session); db.commit()
        return session

    async def poll(self, session):
        data = await self.request('GET', '/status', params={'depositAddress': session.deposit_address})
        status = data.get('status')
        if status not in SWAP_STATES:
            raise ValueError('Provider returned an unknown settlement status.')
        # A finalized receipt cannot regress because an older poll completed later.
        if session.status not in {'SUCCESS', 'REFUNDED', 'FAILED'}:
            session.status = status
            session.updated_at = timestamp()
        details = data.get('swapDetails', {})
        if session.status == 'SUCCESS' and details.get('amountOutFormatted'):
            session.amount_out_formatted = str(details['amountOutFormatted'])
        session.raw_status = json.dumps(data)
        return data

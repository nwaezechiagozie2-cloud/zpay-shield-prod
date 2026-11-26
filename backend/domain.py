import re
from decimal import Decimal, ROUND_UP
from eth_utils import keccak

ESCROW_STATES = ['CREATED', 'FUNDED', 'DELIVERED', 'RELEASED', 'REFUNDED', 'DISPUTED']
SWAP_STATES = {'PENDING_DEPOSIT', 'KNOWN_DEPOSIT_TX', 'INCOMPLETE_DEPOSIT', 'PROCESSING', 'SUCCESS', 'REFUNDED', 'FAILED'}
TERMINAL_SWAP_STATES = {'SUCCESS', 'REFUNDED', 'FAILED'}
ZERO_ADDRESS = '0x' + '0' * 40

def evm_address(value):
    if not re.fullmatch(r'0x[a-fA-F0-9]{40}', value) or value.lower() == ZERO_ADDRESS:
        raise ValueError('Enter a valid nonzero Ethereum address.')
    return value.lower()

def near_testnet(value):
    if not re.fullmatch(r'[a-z0-9]+(?:[._-][a-z0-9]+)*\.testnet', value) and not re.fullmatch(r'[a-f0-9]{64}', value):
        raise ValueError('Sandbox payouts require a NEAR testnet account or implicit account.')
    return value

def validate_refund(address, chain):
    if chain in {'eth', 'base', 'arb', 'bsc', 'aurora', 'ethereum', 'arbitrum'}:
        return evm_address(address)
    if chain == 'near':
        return near_testnet(address)
    if chain in {'sol', 'solana'} and re.fullmatch(r'[1-9A-HJ-NP-Za-km-z]{32,44}', address):
        return address
    raise ValueError('This checkout supports Ethereum, Base, Arbitrum, BSC, Aurora, NEAR and Solana refund addresses.')

def token_amount(usd, price, decimals):
    usd, price = Decimal(str(usd)), Decimal(str(price))
    if usd <= 0 or price <= 0 or not price.is_finite() or not 0 <= decimals <= 24:
        raise ValueError('Invalid token price or amount.')
    precision = min(decimals, 2 if abs(price - 1) < Decimal('.05') else 6)
    amount = (usd / price).quantize(Decimal(10) ** -precision, rounding=ROUND_UP)
    return str(int(amount * 10**decimals)), format(amount, 'f')

def order_key(link_id):
    return '0x' + keccak(text=link_id).hex()

def content_hash(text):
    return '0x' + keccak(text=text).hex()

def payout_hash(address):
    return content_hash(address)

def escrow_actions(link, actor, now, shielded=False):
    actions = []
    if link.state == 'CREATED':
        if actor == link.merchant:
            actions = ['cancel'] if link.onchain else ['create']
        elif link.onchain and actor and actor != link.arbiter:
            actions = ['fund']
    elif link.state == 'FUNDED':
        if actor == link.merchant:
            actions.append('cancel')
            if now <= (link.delivery_deadline or 0):
                actions.append('deliver')
        if actor and now > (link.delivery_deadline or now):
            actions.append('refund')
    elif link.state == 'DELIVERED':
        if actor == link.buyer and now <= (link.inspection_deadline or 0):
            actions += ['approve', 'dispute']
        if actor and now > (link.inspection_deadline or now):
            actions.append('release')
        if actor == link.merchant:
            actions.append('cancel')
    elif link.state == 'DISPUTED' and actor in {link.buyer, link.merchant, link.arbiter}:
        actions += ['evidence', 'vote']
    if actor == link.merchant and int(link.merchant_claim) > 0:
        actions.append('claim' if shielded else 'settle')
    return actions

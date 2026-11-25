import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import io
import csv
import json
import logging
import secrets
import time
from urllib.parse import urlparse

import httpx
from eth_account import Account as EthereumAccount
from eth_account.messages import encode_defunct
from fastapi import FastAPI, Request, Response, HTTPException
from fastapi.responses import FileResponse, StreamingResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select, delete

from .config import Settings, ROOT
from .models import Account, Challenge, Login, Link, Checkout, Evidence, Webhook, make_database, timestamp
from .schemas import ChallengeInput, VerifyInput, LinkInput, QuoteInput, ActionInput, EvidenceInput, SubmitInput, ArbiterInput
from .domain import order_key, content_hash, escrow_actions, TERMINAL_SWAP_STATES, ZERO_ADDRESS
from .chain import Chain, artifact
from .swap import Swap
from .webhooks import enqueue, deliver, validate_url

log = logging.getLogger('zpay')

def serialize(model):
    return {column.name: getattr(model, column.name) for column in model.__table__.columns}

def link_payload(link, actor=None):
    data = serialize(link)
    # Delivery evidence and dispute submissions are only returned to participants.
    data['order_key'] = order_key(link.id)
    data['amount_atomic'] = str(int(Decimal(link.amount_usd) * 10**6))
    data['actions'] = escrow_actions(link, actor, int(time.time())) if link.mode == 'escrow' else []
    return data

def checkout_payload(checkout):
    data = serialize(checkout)
    data['upstream_status'] = json.loads(data.pop('raw_status'))
    return data

def create_app(settings=None, http_client=None):
    settings = settings or Settings()
    settings.validate()
    engine, Session = make_database(settings.database_url)
    client = http_client or httpx.AsyncClient(timeout=12, follow_redirects=False)
    chain, swap = Chain(settings, client), Swap(settings, client)

    async def reconcile(db, link):
        if link.mode != 'escrow' or not settings.contract:
            return
        state = await chain.read_order(link)
        if not state:
            return
        previous = link.state
        for key, value in state.items():
            if key != 'settlement_deposit':
                setattr(link, key, value)
        link.onchain = 1
        link.chain_updated_at = timestamp()
        if link.state != previous:
            enqueue(db, link, 'escrow.' + link.state.lower(), link.id, {'state': link.state, 'amountUsd': link.amount_usd})
        db.commit()

    async def tick():
        with Session() as db:
            for link in db.scalars(select(Link).where(Link.mode == 'escrow')).all():
                try:
                    await reconcile(db, link)
                except Exception:
                    db.rollback()
                    log.warning('Escrow synchronization failed for %s', link.id)
            for checkout in db.scalars(select(Checkout).where(Checkout.status.not_in(TERMINAL_SWAP_STATES))).all():
                try:
                    await swap.poll(checkout)
                    if checkout.status == 'SUCCESS':
                        link = db.get(Link, checkout.link_id)
                        enqueue(db, link, 'payment.succeeded', checkout.deposit_address, {'depositAddress': checkout.deposit_address, 'amountUsd': link.amount_usd, 'settledOutput': checkout.amount_out_formatted})
                    db.commit()
                except Exception:
                    db.rollback()
                    log.warning('Swap synchronization failed for %s', checkout.deposit_address)
            await deliver(db, client)
            db.execute(delete(Challenge).where(Challenge.expires < int(time.time())))
            db.execute(delete(Login).where(Login.expires < int(time.time())))
            db.commit()

    async def worker():
        while True:
            try:
                await tick()
            except Exception:
                log.exception('Background synchronization failed')
            await asyncio.sleep(settings.sync_seconds)

    @asynccontextmanager
    async def lifespan(app):
        task = asyncio.create_task(worker()) if settings.sync_seconds > 0 else None
        yield
        if task:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        if http_client is None:
            await client.aclose()
        engine.dispose()

    app = FastAPI(title='ZPay Shield', version='2.0.0', lifespan=lifespan)
    app.state.session_factory = Session
    app.state.chain = chain
    app.state.swap = swap
    app.state.tick = tick

    @app.exception_handler(ValueError)
    async def validation_error(request, error):
        return JSONResponse({'detail': str(error)}, status_code=400)

    @app.exception_handler(httpx.HTTPError)
    async def provider_error(request, error):
        return JSONResponse({'detail': 'Payment provider or Ethereum RPC is unavailable. Retry shortly.'}, status_code=502)

    @app.middleware('http')
    async def security(request, call_next):
        if request.method in {'POST', 'PATCH', 'DELETE'}:
            origin = request.headers.get('origin')
            expected = urlparse(settings.app_url)
            if origin and urlparse(origin).netloc != expected.netloc:
                return JSONResponse({'detail': 'Cross-origin request rejected.'}, status_code=403)
            if int(request.headers.get('content-length', '0')) > 32_768:
                return JSONResponse({'detail': 'Request is too large.'}, status_code=413)
        response = await call_next(request)
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'same-origin'
        response.headers['Content-Security-Policy'] = "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
        if request.url.path.startswith('/api/'):
            response.headers['Cache-Control'] = 'no-store'
        return response

    def actor(request, db, required=True):
        token = request.cookies.get('zpay_session', '')
        login = db.get(Login, hashlib.sha256(token.encode()).hexdigest()) if token else None
        if not login or login.expires < time.time():
            if required:
                raise HTTPException(401, 'Connect and sign in with your Ethereum wallet.')
            return None
        return login.address

    def find_link(db, link_id):
        link = db.get(Link, link_id)
        if not link:
            raise HTTPException(404, 'Invoice not found.')
        return link

    def merchant_only(link, address):
        if address != link.merchant:
            raise HTTPException(403, 'Merchant wallet required.')

    @app.get('/healthz')
    async def health():
        with engine.connect() as conn:
            from sqlalchemy import text
            conn.execute(text('SELECT 1'))
        return {'status': 'ok', 'backend': 'fastapi', 'mode': settings.mode}

    @app.get('/api/config')
    async def config():
        return {
            'mode': settings.mode, 'chain_id': settings.chain_id, 'chain_name': 'Ethereum Sepolia',
            'contract_address': settings.contract, 'token_address': settings.token,
            'escrow_configured': bool(settings.contract and settings.token),
            'fee_bps': settings.fee_bps if settings.fee_recipient else 0,
            'payout_asset': 'NEAR testnet USDC / wNEAR', 'shielded_settlement_verified': False,
            'defaults': {'delivery_seconds': 604800, 'inspection_seconds': 172800},
            'faucet_url': 'https://app.usetidepool.tech/faucet',
        }

    @app.post('/api/auth/challenge')
    async def challenge(body: ChallengeInput):
        nonce = secrets.token_hex(16)
        now = int(time.time())
        domain = urlparse(settings.app_url).netloc
        message = f'{domain} requests your signature to sign in to ZPay Shield.\n\nWallet: {body.address}\nChain ID: {settings.chain_id}\nNonce: {nonce}\nExpires: {now + 300}\n\nThis signature does not authorize a transaction or transfer funds.'
        with Session() as db:
            # Bound outstanding challenges per address.
            db.execute(delete(Challenge).where(Challenge.address == body.address))
            db.add(Challenge(nonce=nonce, address=body.address, message=message, expires=now + 300)); db.commit()
        return {'nonce': nonce, 'message': message}

    @app.post('/api/auth/verify')
    async def verify(body: VerifyInput, response: Response):
        with Session() as db:
            pending = db.get(Challenge, body.nonce)
            if not pending or pending.expires < time.time():
                raise HTTPException(401, 'Sign-in challenge expired or already used.')
            try:
                recovered = EthereumAccount.recover_message(encode_defunct(text=pending.message), signature=body.signature).lower()
            except Exception:
                raise HTTPException(401, 'Invalid wallet signature.') from None
            if recovered != pending.address:
                raise HTTPException(401, 'Signature belongs to another wallet.')
            # Atomic nonce consumption also prevents simultaneous replay requests.
            consumed = db.execute(delete(Challenge).where(Challenge.nonce == body.nonce))
            if consumed.rowcount != 1:
                raise HTTPException(401, 'Sign-in challenge already used.')
            if not db.get(Account, recovered):
                db.add(Account(address=recovered, webhook_secret=secrets.token_hex(32)))
            token = secrets.token_urlsafe(32)
            db.add(Login(token_hash=hashlib.sha256(token.encode()).hexdigest(), address=recovered, expires=int(time.time()) + 43200)); db.commit()
        response.set_cookie('zpay_session', token, httponly=True, secure=settings.secure_cookies, samesite='strict', max_age=43200)
        return {'address': recovered}

    @app.get('/api/auth/me')
    async def me(request: Request):
        with Session() as db:
            return {'address': actor(request, db, False)}

    @app.post('/api/auth/logout')
    async def logout(request: Request, response: Response):
        with Session() as db:
            token = request.cookies.get('zpay_session', '')
            db.execute(delete(Login).where(Login.token_hash == hashlib.sha256(token.encode()).hexdigest())); db.commit()
        response.delete_cookie('zpay_session')
        return {'ok': True}

    @app.get('/api/account/webhook-secret')
    async def webhook_secret(request: Request):
        with Session() as db:
            address = actor(request, db)
            return {'secret': db.get(Account, address).webhook_secret}

    @app.get('/api/tokens')
    async def tokens():
        return {'tokens': await swap.tokens(), 'source': 'tidepool-testnet'}

    @app.get('/api/links')
    async def dashboard(request: Request):
        with Session() as db:
            address = actor(request, db)
            links = db.scalars(select(Link).where(Link.merchant == address).order_by(Link.created_at.desc())).all()
            participant_orders = db.scalars(select(Link).where(Link.mode == 'escrow', (Link.buyer == address) | (Link.arbiter == address)).order_by(Link.created_at.desc())).all()
            sessions = db.scalars(select(Checkout).join(Link).where(Link.merchant == address).order_by(Checkout.updated_at.desc())).all()
            events = db.scalars(select(Webhook).join(Link).where(Link.merchant == address).limit(30)).all()
            return {'links': [link_payload(link, address) for link in links], 'participating': [link_payload(link, address) for link in participant_orders], 'ledger': [checkout_payload(s) for s in sessions], 'webhooks': [serialize(e) for e in events],
                    'stats': {'links': len(links), 'locked_usdc': str(sum(Decimal(l.amount_usd) for l in links if l.state in {'FUNDED', 'DELIVERED', 'DISPUTED'})), 'settled_count': sum(s.status == 'SUCCESS' for s in sessions)}}

    @app.post('/api/links', status_code=201)
    async def create_link(body: LinkInput, request: Request):
        await validate_url(body.webhook_url)
        with Session() as db:
            address = actor(request, db)
            if body.arbiter == address:
                raise ValueError('Arbiter must be a different wallet from the merchant.')
            data = body.model_dump()
            data['amount_usd'] = format(body.amount_usd, '.2f')
            link = Link(id='lnk_' + secrets.token_hex(8), merchant=address, **data)
            db.add(link); db.commit()
            return {'link': link_payload(link, address), 'pay_url': '/pay/' + link.id}

    @app.get('/api/links/{link_id}')
    async def public_link(link_id: str, request: Request):
        with Session() as db:
            link = find_link(db, link_id)
            address = actor(request, db, False)
            payload = link_payload(link, address)
            payload.pop('webhook_url', None)
            return {'link': payload, 'is_participant': bool(address and address in {link.merchant, link.buyer, link.arbiter})}

    @app.patch('/api/links/{link_id}/arbiter')
    async def update_arbiter(link_id: str, body: ArbiterInput, request: Request):
        with Session() as db:
            link = find_link(db, link_id); address = actor(request, db); merchant_only(link, address)
            if link.onchain or link.state != 'CREATED' or body.address == address:
                raise ValueError('Only undeployed drafts can set a distinct arbiter.')
            link.arbiter = body.address; db.commit()
            return {'link': link_payload(link, address)}

    @app.post('/api/links/{link_id}/sync')
    async def sync_order(link_id: str, request: Request):
        with Session() as db:
            address = actor(request, db); link = find_link(db, link_id)
            await reconcile(db, link)
            return {'link': link_payload(link, address)}

    @app.post('/api/links/{link_id}/transaction')
    async def transaction(link_id: str, body: ActionInput, request: Request):
        with Session() as db:
            address = actor(request, db); link = find_link(db, link_id)
            await chain.verify_contract()
            await reconcile(db, link)
            now = await chain.network_time()
            if body.action == 'settle':
                session = db.get(Checkout, body.deposit_address)
                if not session or session.link_id != link.id or session.purpose != 'escrow' or session.owner != address:
                    raise ValueError('Request a settlement quote for this invoice first.')
                deadline = datetime.fromisoformat(session.deadline.replace('Z', '+00:00'))
                if deadline.timestamp() <= now + 60 or session.status != 'PENDING_DEPOSIT':
                    raise ValueError('Settlement quote has expired or is already used. Request a fresh quote.')
                expected_amount = Decimal(link.merchant_claim) / 10**6
                if Decimal(session.amount_in_formatted) != expected_amount:
                    raise ValueError('Settlement quote amount does not match the released claim.')
            return await chain.prepare(link, body, address, now)

    @app.post('/api/escrow/deployment')
    async def deployment(request: Request):
        from .chain import calldata
        from eth_abi import encode
        with Session() as db:
            address = actor(request, db)
        tokens = await swap.tokens()
        token = next((t for t in tokens if t['blockchain'] == 'eth' and t.get('contractAddress', '').lower() == settings.token and t['symbol'] == 'USDC' and t['decimals'] == 6), None)
        if not token:
            raise ValueError('Configured token is not the provider Ethereum Sepolia USDC.')
        if int(await chain.rpc('eth_chainId', []), 16) != settings.chain_id:
            raise ValueError('RPC is not Ethereum Sepolia.')
        return {'transaction': {'from': address, 'data': artifact()['bytecode'] + encode(['address'], [settings.token]).hex(), 'value': '0x0', 'chainId': hex(settings.chain_id)}, 'token_address': settings.token}

    @app.get('/api/transactions/{tx_hash}')
    async def receipt(tx_hash: str, request: Request):
        import re
        with Session() as db:
            actor(request, db)
        if not re.fullmatch(r'0x[a-fA-F0-9]{64}', tx_hash):
            raise ValueError('Invalid Ethereum transaction hash.')
        result = await chain.rpc('eth_getTransactionReceipt', [tx_hash])
        if not result:
            return {'confirmed': False, 'confirmations': 0}
        latest = int(await chain.rpc('eth_blockNumber', []), 16)
        confirmations = max(0, latest - int(result['blockNumber'], 16) + 1)
        return {'confirmed': confirmations >= settings.confirmations, 'confirmations': confirmations,
                'success': int(result['status'], 16) == 1, 'contract_address': result.get('contractAddress')}

    @app.post('/api/status/{deposit_address}/transaction')
    async def instant_transaction(deposit_address: str, request: Request):
        from .chain import calldata
        with Session() as db:
            address = actor(request, db); session = db.get(Checkout, deposit_address)
            if not session or session.owner != address or session.purpose != 'instant':
                raise HTTPException(404, 'Instant checkout session not found.')
            if session.status != 'PENDING_DEPOSIT' or datetime.fromisoformat(session.deadline.replace('Z', '+00:00')).timestamp() <= time.time() + 60:
                raise ValueError('Quote is expired or already processing.')
            tokens = await swap.tokens()
            token = next((t for t in tokens if t['assetId'] == session.origin_asset), None)
            if not token or token['blockchain'] != 'eth':
                raise ValueError('Connected wallet payments are supported on Ethereum Sepolia. Other chains use manual transfers.')
            from .domain import evm_address
            target = evm_address(token.get('contractAddress', ''))
            deposit = evm_address(session.deposit_address)
            atomic = int(Decimal(session.amount_in_formatted) * 10**token['decimals'])
            return {'transaction': {'from': address, 'to': target, 'data': calldata('transfer(address,uint256)', ['address', 'uint256'], [deposit, atomic]), 'value': '0x0', 'chainId': hex(settings.chain_id)}}

    @app.get('/api/links/{link_id}/evidence')
    async def evidence_list(link_id: str, request: Request):
        with Session() as db:
            address = actor(request, db); link = find_link(db, link_id)
            if address not in {link.merchant, link.buyer, link.arbiter}:
                raise HTTPException(403, 'Evidence is only visible to escrow participants.')
            return {'evidence': [serialize(e) for e in db.scalars(select(Evidence).where(Evidence.link_id == link.id).order_by(Evidence.created_at)).all()]}

    @app.post('/api/links/{link_id}/evidence', status_code=201)
    async def add_evidence(link_id: str, body: EvidenceInput, request: Request):
        with Session() as db:
            address = actor(request, db); link = find_link(db, link_id)
            await reconcile(db, link)
            digest = content_hash(body.content)
            if body.kind == 'delivery':
                if address != link.merchant or link.delivery_hash != digest or link.state not in {'DELIVERED', 'DISPUTED', 'RELEASED', 'REFUNDED'}:
                    raise ValueError('Delivery metadata must match the confirmed on-chain proof hash.')
            elif link.state != 'DISPUTED' or address not in {link.merchant, link.buyer, link.arbiter}:
                raise HTTPException(403, 'Only participants in an open dispute can submit evidence.')
            existing = db.scalar(select(Evidence).where(Evidence.link_id == link.id, Evidence.author == address, Evidence.digest == digest))
            if existing:
                return {'evidence': serialize(existing)}
            entry = Evidence(id='ev_' + secrets.token_hex(8), link_id=link.id, author=address, kind=body.kind, content=body.content, digest=digest)
            db.add(entry); db.commit()
            return {'evidence': serialize(entry)}

    @app.post('/api/links/{link_id}/quote', status_code=201)
    async def quote(link_id: str, body: QuoteInput, request: Request):
        with Session() as db:
            address = actor(request, db); link = find_link(db, link_id)
            purpose = 'escrow' if link.mode == 'escrow' else 'instant'
            if purpose == 'escrow':
                await reconcile(db, link)
            session = await swap.create_quote(db, link, address, body.origin_asset, body.refund_address, purpose)
            return {'session': checkout_payload(session)}

    @app.get('/api/status/{deposit_address}')
    async def status(deposit_address: str, request: Request):
        with Session() as db:
            address = actor(request, db)
            session = db.get(Checkout, deposit_address)
            if not session:
                raise HTTPException(404, 'Checkout session not found.')
            link = find_link(db, session.link_id)
            if address not in {session.owner, link.merchant}:
                raise HTTPException(403, 'This checkout belongs to another wallet.')
            if session.status not in TERMINAL_SWAP_STATES:
                await swap.poll(session)
            if session.status == 'SUCCESS':
                enqueue(db, link, 'payment.succeeded', session.deposit_address, {'depositAddress': session.deposit_address, 'amountUsd': link.amount_usd, 'settledOutput': session.amount_out_formatted})
            db.commit()
            return {'session': checkout_payload(session)}

    @app.post('/api/status/{deposit_address}/submit')
    async def submit(deposit_address: str, body: SubmitInput, request: Request):
        with Session() as db:
            address = actor(request, db); session = db.get(Checkout, deposit_address)
            if not session or session.owner != address:
                raise HTTPException(404, 'Checkout session not found for this wallet.')
            await swap.request('POST', '/deposit/submit', json={'depositAddress': deposit_address, 'txHash': body.tx_hash})
            await swap.poll(session); db.commit()
            return {'session': checkout_payload(session)}

    @app.get('/api/status/{deposit_address}/qr.svg')
    async def deposit_qr(deposit_address: str, request: Request):
        import qrcode
        import qrcode.image.svg
        with Session() as db:
            address = actor(request, db); session = db.get(Checkout, deposit_address)
            if not session:
                raise HTTPException(404, 'Checkout session not found.')
            link = find_link(db, session.link_id)
            if address not in {session.owner, link.merchant}:
                raise HTTPException(403, 'This checkout belongs to another wallet.')
            code = qrcode.make(session.deposit_address, image_factory=qrcode.image.svg.SvgPathImage)
            return Response(content=code.to_string(), media_type='image/svg+xml')

    @app.get('/api/ledger.csv')
    async def export(request: Request):
        with Session() as db:
            address = actor(request, db)
            rows = db.execute(select(Checkout, Link).join(Link).where(Link.merchant == address)).all()
            out = io.StringIO(); writer = csv.writer(out)
            writer.writerow(['Updated UTC', 'Invoice', 'Title', 'USD', 'Origin token', 'Origin chain', 'Deposit', 'Payout', 'Status'])
            def safe(value):
                text = str(value)
                return "'" + text if text.startswith(('=', '+', '-', '@', '\t', '\r')) else text
            for session, link in rows:
                writer.writerow([safe(v) for v in [session.updated_at, link.id, link.title, link.amount_usd, session.origin_symbol, session.origin_blockchain, session.deposit_address, session.amount_out_formatted, session.status]])
            return StreamingResponse(iter([out.getvalue()]), media_type='text/csv', headers={'Content-Disposition': 'attachment; filename="zpay-settlements.csv"'})

    app.mount('/static', StaticFiles(directory=ROOT / 'static'), name='static')

    @app.get('/')
    @app.get('/pay/{link_id}')
    async def index(link_id: str = ''):
        return FileResponse(ROOT / 'static' / 'index.html')

    return app

app = create_app()

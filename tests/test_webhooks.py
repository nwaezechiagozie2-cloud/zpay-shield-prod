import asyncio
import hashlib
import hmac
import json
import httpx
from backend.models import Account, Link, Webhook
from backend.webhooks import enqueue, deliver

def test_webhook_failure_retries_with_stable_event_id_and_valid_signature(tmp_path,monkeypatch):
    from backend.models import make_database
    engine,Session=make_database(f'sqlite:///{tmp_path}/hooks.db')
    merchant='0x'+'1'*40
    secret='ab'*32
    with Session() as db:
        db.add(Account(address=merchant,webhook_secret=secret))
        link=Link(id='invoice',merchant=merchant,title='Test',amount_usd='1.00',payout_address='merchant.testnet',mode='instant',webhook_url='https://example.com/webhook')
        db.add(link);db.commit()
        enqueue(db,link,'payment.succeeded','deposit',{'amountUsd':'1.00'})
        enqueue(db,link,'payment.succeeded','deposit',{'amountUsd':'1.00'})
        db.commit()
    seen=[]
    async def checked(url):return 'https://93.184.216.34/webhook','example.com'
    monkeypatch.setattr('backend.webhooks.validate_url',checked)
    def transport(request):
        seen.append(request)
        return httpx.Response(500 if len(seen)==1 else 200)
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
            with Session() as db:
                await deliver(db,client)
                from sqlalchemy import select
                item=db.scalar(select(Webhook))
                assert not item.delivered and item.attempts==1 and item.status_code==500
                item.next_attempt=0;db.commit()
                await deliver(db,client)
                assert item.delivered and item.attempts==2
    asyncio.run(run())
    assert len(seen)==2 and seen[0].headers['idempotency-key']==seen[1].headers['idempotency-key']
    assert seen[0].headers['host']=='example.com'
    timestamp,signature=seen[0].headers['x-zpay-signature'].split(',')
    expected=hmac.new(bytes.fromhex(secret),timestamp.removeprefix('t=').encode()+b'.'+seen[0].content,hashlib.sha256).hexdigest()
    assert signature=='v1='+expected
    engine.dispose()

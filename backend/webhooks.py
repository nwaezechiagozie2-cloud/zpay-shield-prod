import asyncio
import hashlib
import hmac
import ipaddress
import json
import socket
import time
from urllib.parse import urlparse
from sqlalchemy import select
from .models import Account, Webhook

async def validate_url(url):
    if not url:
        return
    parsed = urlparse(url)
    if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password or parsed.port not in {None, 443}:
        raise ValueError('Webhooks require a public HTTPS URL on port 443.')
    try:
        addresses = await asyncio.to_thread(socket.getaddrinfo, parsed.hostname, 443, type=socket.SOCK_STREAM)
    except socket.gaierror:
        raise ValueError('Webhook hostname could not be resolved.') from None
    if not addresses or any(not ipaddress.ip_address(info[4][0]).is_global for info in addresses):
        raise ValueError('Webhook destinations must resolve to public IP addresses.')
    # Pin the checked address for delivery, retaining the original TLS hostname.
    # This closes the second-DNS-lookup gap between validation and connection.
    ip = addresses[0][4][0]
    authority = '[' + ip + ']' if ':' in ip else ip
    target = 'https://' + authority + (parsed.path or '/') + ('?' + parsed.query if parsed.query else '')
    return target, parsed.hostname

def enqueue(db, link, event, identifier, details):
    if not link.webhook_url:
        return
    key = hashlib.sha256((identifier + ':' + event).encode()).hexdigest()
    if not db.get(Webhook, key):
        db.add(Webhook(id=key, link_id=link.id, event=event, payload=json.dumps({'id': key, 'event': event, 'linkId': link.id, **details}, separators=(',', ':'))))

async def deliver(db, client):
    from .models import Link
    now = int(time.time())
    pending = db.scalars(select(Webhook).where(Webhook.delivered == 0, Webhook.attempts < 8, Webhook.next_attempt <= now)).all()
    for item in pending:
        link = db.get(Link, item.link_id)
        account = db.get(Account, link.merchant)
        item.attempts += 1
        try:
            target, hostname = await validate_url(link.webhook_url)
            signed_at = str(now)
            signature = hmac.new(bytes.fromhex(account.webhook_secret), (signed_at + '.' + item.payload).encode(), hashlib.sha256).hexdigest()
            response = await client.post(target, content=item.payload, headers={'Host': hostname, 'Content-Type': 'application/json', 'X-ZPay-Event': item.event, 'X-ZPay-Signature': f't={signed_at},v1={signature}', 'Idempotency-Key': item.id}, extensions={'sni_hostname': hostname}, follow_redirects=False)
            item.status_code = response.status_code
            item.delivered = int(response.is_success)
        except Exception:
            item.status_code = 0
        item.next_attempt = now + min(3600, 15 * 2**item.attempts)
        db.commit()

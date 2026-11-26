from datetime import datetime, timezone
from sqlalchemy import BigInteger, String, Integer, Text, ForeignKey, create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker
from .config import database_url, ROOT

def timestamp():
    return datetime.now(timezone.utc).isoformat()

class Base(DeclarativeBase):
    pass

class Account(Base):
    __tablename__ = 'accounts'
    address: Mapped[str] = mapped_column(String(42), primary_key=True)
    webhook_secret: Mapped[str] = mapped_column(String(64))

class Challenge(Base):
    __tablename__ = 'auth_challenges'
    nonce: Mapped[str] = mapped_column(String(64), primary_key=True)
    address: Mapped[str] = mapped_column(String(42))
    message: Mapped[str] = mapped_column(Text)
    expires: Mapped[int] = mapped_column(Integer)

class Login(Base):
    __tablename__ = 'logins'
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    address: Mapped[str] = mapped_column(String(42))
    expires: Mapped[int] = mapped_column(Integer)

class Link(Base):
    __tablename__ = 'payment_links'
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    merchant: Mapped[str] = mapped_column(String(42), index=True)
    title: Mapped[str] = mapped_column(String(160))
    amount_usd: Mapped[str] = mapped_column(String(32))
    payout_address: Mapped[str] = mapped_column(String(256))
    zcash_address: Mapped[str | None] = mapped_column(String(512), nullable=True)
    mode: Mapped[str] = mapped_column(String(12))
    arbiter: Mapped[str | None] = mapped_column(String(42), nullable=True)
    delivery_seconds: Mapped[int] = mapped_column(Integer, default=604800)
    inspection_seconds: Mapped[int] = mapped_column(Integer, default=172800)
    state: Mapped[str] = mapped_column(String(24), default='CREATED')
    buyer: Mapped[str | None] = mapped_column(String(42), nullable=True)
    delivery_deadline: Mapped[int | None] = mapped_column(Integer, nullable=True)
    inspection_deadline: Mapped[int | None] = mapped_column(Integer, nullable=True)
    delivery_hash: Mapped[str | None] = mapped_column(String(66), nullable=True)
    merchant_claim: Mapped[str] = mapped_column(String(32), default='0')
    buyer_refund: Mapped[str] = mapped_column(String(32), default='0')
    onchain: Mapped[int] = mapped_column(Integer, default=0)
    chain_updated_at: Mapped[str | None] = mapped_column(String(40), nullable=True)
    webhook_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    created_at: Mapped[str] = mapped_column(String(40), default=timestamp)

class Checkout(Base):
    __tablename__ = 'checkout_sessions'
    deposit_address: Mapped[str] = mapped_column(String(256), primary_key=True)
    link_id: Mapped[str] = mapped_column(ForeignKey('payment_links.id'), index=True)
    owner: Mapped[str] = mapped_column(String(42))
    origin_asset: Mapped[str] = mapped_column(String(256))
    origin_symbol: Mapped[str] = mapped_column(String(32))
    origin_blockchain: Mapped[str] = mapped_column(String(32))
    destination_asset: Mapped[str] = mapped_column(String(256))
    amount_in_formatted: Mapped[str] = mapped_column(String(64))
    amount_out_formatted: Mapped[str] = mapped_column(String(64))
    deadline: Mapped[str] = mapped_column(String(64))
    refund_address: Mapped[str] = mapped_column(String(256))
    status: Mapped[str] = mapped_column(String(32), default='PENDING_DEPOSIT')
    correlation_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    purpose: Mapped[str] = mapped_column(String(12), default='instant')
    updated_at: Mapped[str] = mapped_column(String(40), default=timestamp)
    raw_status: Mapped[str] = mapped_column(Text, default='{}')

class MayaDeposit(Base):
    __tablename__ = 'maya_deposits'
    checkout_id: Mapped[str] = mapped_column(ForeignKey('checkout_sessions.deposit_address'), primary_key=True)
    vault: Mapped[str] = mapped_column(String(42))
    memo: Mapped[str] = mapped_column(String(512))
    receiver: Mapped[str] = mapped_column(String(100))
    amount: Mapped[int] = mapped_column(BigInteger)
    expiry: Mapped[int] = mapped_column(BigInteger)
    first_block: Mapped[int] = mapped_column(BigInteger)
    deposit_key: Mapped[str] = mapped_column(String(64), unique=True)
    source_tx: Mapped[str | None] = mapped_column(String(66), unique=True, nullable=True)
    source_nonce: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

class MayaActiveCheckout(Base):
    __tablename__ = 'maya_active_checkouts'
    link_id: Mapped[str] = mapped_column(ForeignKey('payment_links.id'), primary_key=True)
    owner: Mapped[str] = mapped_column(String(42), primary_key=True)
    checkout_id: Mapped[str] = mapped_column(ForeignKey('checkout_sessions.deposit_address'), unique=True)

class Evidence(Base):
    __tablename__ = 'evidence'
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    link_id: Mapped[str] = mapped_column(ForeignKey('payment_links.id'), index=True)
    author: Mapped[str] = mapped_column(String(42))
    kind: Mapped[str] = mapped_column(String(16))
    content: Mapped[str] = mapped_column(Text)
    digest: Mapped[str] = mapped_column(String(66))
    created_at: Mapped[str] = mapped_column(String(40), default=timestamp)

class Webhook(Base):
    __tablename__ = 'webhook_outbox'
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    link_id: Mapped[str] = mapped_column(ForeignKey('payment_links.id'))
    event: Mapped[str] = mapped_column(String(32))
    payload: Mapped[str] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    delivered: Mapped[int] = mapped_column(Integer, default=0)
    status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    next_attempt: Mapped[int] = mapped_column(Integer, default=0)

def make_database(url):
    url = database_url(url)
    if url.startswith('sqlite'):
        (ROOT / 'var').mkdir(exist_ok=True)
    engine = create_engine(url, connect_args={'check_same_thread': False} if url.startswith('sqlite') else {}, pool_pre_ping=True)
    Base.metadata.create_all(engine)
    return engine, sessionmaker(engine, expire_on_commit=False)

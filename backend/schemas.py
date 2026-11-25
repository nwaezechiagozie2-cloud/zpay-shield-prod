from decimal import Decimal
from typing import Literal
from pydantic import BaseModel, Field, field_validator
from .domain import evm_address, near_testnet

class ChallengeInput(BaseModel):
    address: str
    _address = field_validator('address')(evm_address)

class VerifyInput(BaseModel):
    nonce: str = Field(max_length=64)
    signature: str = Field(max_length=200)

class LinkInput(BaseModel):
    title: str = Field(min_length=2, max_length=160)
    amount_usd: Decimal = Field(gt=0, le=1_000_000, decimal_places=2)
    payout_address: str = Field(max_length=256)
    zcash_address: str | None = Field(default=None, max_length=512)
    mode: Literal['instant', 'escrow'] = 'escrow'
    arbiter: str | None = None
    delivery_seconds: int = Field(default=604800, ge=3600, le=7776000)
    inspection_seconds: int = Field(default=172800, ge=3600, le=2592000)
    webhook_url: str | None = Field(default=None, max_length=512)
    _payout = field_validator('payout_address')(near_testnet)

    @field_validator('title')
    @classmethod
    def title_trim(cls, value):
        if len(value.strip()) < 2:
            raise ValueError('Title must have at least two characters.')
        return value.strip()

    @field_validator('arbiter')
    @classmethod
    def arbiter_address(cls, value):
        return evm_address(value) if value else None

class QuoteInput(BaseModel):
    origin_asset: str = Field(max_length=256)
    refund_address: str = Field(max_length=256)

class ActionInput(BaseModel):
    action: Literal['create', 'fund', 'deliver', 'approve', 'release', 'refund', 'cancel', 'dispute', 'vote', 'settle']
    proof: str = Field(default='', max_length=4000)
    buyer_bps: int = Field(default=10000, ge=0, le=10000)
    deposit_address: str = Field(default='', max_length=256)

class EvidenceInput(BaseModel):
    kind: Literal['delivery', 'dispute']
    content: str = Field(min_length=3, max_length=4000)

class SubmitInput(BaseModel):
    tx_hash: str = Field(min_length=10, max_length=256)

class ArbiterInput(BaseModel):
    address: str
    _address = field_validator('address')(evm_address)

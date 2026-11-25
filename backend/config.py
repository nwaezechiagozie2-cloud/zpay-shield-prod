from dataclasses import dataclass
from pathlib import Path
import os
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / '.env')

@dataclass(frozen=True)
class Settings:
    database_url: str = os.getenv('DATABASE_URL', 'sqlite:///./var/zpay.db')
    app_url: str = os.getenv('APP_URL', 'http://localhost:8000').rstrip('/')
    mode: str = os.getenv('ZPAY_MODE', 'testnet')
    upstream: str = os.getenv('UPSTREAM_BASE_URL', 'https://www.usetidepool.tech/v0').rstrip('/')
    api_key: str = os.getenv('ONECLICK_API_KEY', '')
    fee_recipient: str = os.getenv('PLATFORM_FEE_RECIPIENT', '')
    fee_bps: int = int(os.getenv('PLATFORM_FEE_BPS', '75'))
    rpc_url: str = os.getenv('EVM_RPC_URL', 'https://ethereum-sepolia-rpc.publicnode.com')
    chain_id: int = int(os.getenv('EVM_CHAIN_ID', '11155111'))
    contract: str = os.getenv('ESCROW_CONTRACT_ADDRESS', '').lower()
    token: str = os.getenv('ESCROW_TOKEN_ADDRESS', '0x2e6AD9E6D59bB4585ea0E6762c3b637dde29DAD2').lower()
    confirmations: int = int(os.getenv('EVM_CONFIRMATIONS', '2'))
    sync_seconds: int = int(os.getenv('BACKGROUND_SYNC_SECONDS', '15'))
    secure_cookies: bool = os.getenv('SECURE_COOKIES', 'false').lower() == 'true'

    def validate(self):
        if self.mode != 'testnet' or self.chain_id != 11155111:
            raise ValueError('This build supports Ethereum Sepolia and Tidepool testnet only. Live shielded settlement is not verified.')
        if not 0 <= self.fee_bps <= 500 or self.confirmations < 1:
            raise ValueError('Invalid fee or confirmation configuration.')
        if os.getenv('DYNO') and self.database_url.startswith('sqlite'):
            raise ValueError('Heroku requires DATABASE_URL pointing to durable Postgres storage.')

def database_url(url: str) -> str:
    if url.startswith(('postgres://', 'postgresql://')):
        return 'postgresql+psycopg://' + url.split('://', 1)[1]
    return url

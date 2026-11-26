from dataclasses import dataclass
from pathlib import Path
import os
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / '.env')

MAINNET_USDC = '0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48'
TESTNET_USDC = '0x2e6ad9e6d59bb4585ea0e6762c3b637dde29dad2'

@dataclass(frozen=True)
class Settings:
    database_url: str = os.getenv('DATABASE_URL', 'sqlite:///./var/zpay.db')
    app_url: str = os.getenv('APP_URL', 'http://localhost:8000').rstrip('/')
    mode: str = os.getenv('ZPAY_MODE', 'testnet')
    upstream: str = os.getenv('UPSTREAM_BASE_URL', 'https://www.usetidepool.tech/v0').rstrip('/')
    api_key: str = os.getenv('ONECLICK_API_KEY', '')
    fee_recipient: str = os.getenv('PLATFORM_FEE_RECIPIENT', '')
    fee_bps: int = int(os.getenv('PLATFORM_FEE_BPS', '75'))
    rpc_url: str = os.getenv('EVM_RPC_URL', '')
    chain_id: int = int(os.getenv('EVM_CHAIN_ID') or '0')
    contract: str = os.getenv('ESCROW_CONTRACT_ADDRESS', '').lower()
    token: str = os.getenv('ESCROW_TOKEN_ADDRESS', '').lower()
    maya_node: str = os.getenv('MAYA_NODE_URL', 'https://mayanode.mayachain.info').rstrip('/')
    confirmations: int = int(os.getenv('EVM_CONFIRMATIONS', '2'))
    sync_seconds: int = int(os.getenv('BACKGROUND_SYNC_SECONDS', '15'))
    secure_cookies: bool = os.getenv('SECURE_COOKIES', 'false').lower() == 'true'

    def __post_init__(self):
        mainnet = self.mode == 'mainnet'
        if not self.chain_id:
            object.__setattr__(self, 'chain_id', 1 if mainnet else 11155111)
        if not self.rpc_url:
            network = 'ethereum' if mainnet else 'ethereum-sepolia'
            object.__setattr__(self, 'rpc_url', f'https://{network}-rpc.publicnode.com')
        if not self.token:
            object.__setattr__(self, 'token', MAINNET_USDC if mainnet else TESTNET_USDC)

    @property
    def chain_name(self):
        return 'Ethereum mainnet' if self.mode == 'mainnet' else 'Ethereum Sepolia'

    def validate(self):
        if self.mode not in {'testnet', 'mainnet'} or self.chain_id != (1 if self.mode == 'mainnet' else 11155111):
            raise ValueError('Use Ethereum mainnet in mainnet mode or Ethereum Sepolia in testnet mode.')
        if self.mode == 'mainnet' and self.token != MAINNET_USDC:
            raise ValueError('Shielded payouts require Ethereum mainnet USDC.')
        if not 0 <= self.fee_bps <= 500 or self.confirmations < 1:
            raise ValueError('Invalid fee or confirmation configuration.')
        if os.getenv('DYNO') and self.database_url.startswith('sqlite'):
            raise ValueError('Heroku requires DATABASE_URL pointing to durable Postgres storage.')

def database_url(url: str) -> str:
    if url.startswith(('postgres://', 'postgresql://')):
        return 'postgresql+psycopg://' + url.split('://', 1)[1]
    return url

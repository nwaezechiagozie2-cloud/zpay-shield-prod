# ZPay Shield — Python / FastAPI escrow build

ZPay Shield supports instant checkout and non-custodial stablecoin escrow. The default mode uses Ethereum Sepolia and Tidepool. Mainnet mode uses Ethereum USDC and pays shielded ZEC through MAYAChain.

## Run locally

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

Open http://localhost:8000. API documentation: http://localhost:8000/docs. Health check: `/healthz`.

This workspace already has a `.venv` with the required packages. It reuses installed Python packages to reduce downloads; no Node dependencies are required to serve the frontend. The plain JavaScript interface uses the wallet's EIP-1193 provider directly. MetaMask and Rabby are supported through their injected provider.

## What works with one funded wallet

Connect your Ethereum Sepolia wallet and sign the sign-in message. Create instant checkout links or escrow drafts. A draft can omit the arbiter until the other accounts are ready. Instant checkout uses a fresh live Tidepool quote and can send its Ethereum test USDC directly from your connected wallet. Other supported origin chains use manual deposits.

The merchant's EVM wallet signs escrow actions; the merchant's NEAR testnet account receives sandbox swap payouts. Keep an optional Zodl address in invoice settings for the later shielded settlement milestone.

## Escrow setup

1. Fund the buyer with Tidepool **Ethereum Sepolia** test USDC and Sepolia ETH. Merchant and arbiter need ETH for their on-chain actions. All three parties must be distinct addresses. Get tokens at https://app.usetidepool.tech/faucet.
2. The default escrow token is `0x2e6AD9E6D59bB4585ea0E6762c3b637dde29DAD2`, checked against Tidepool's live `/v0/tokens` response during this build. Circle test USDC is a different token. Recheck provider metadata before deployment if the sandbox changes.
3. Compiled artifacts are included. To rebuild them, run `npm ci --ignore-scripts --no-audit --no-fund` then `npm run compile`. The compiler is pinned to Solidity 0.8.30, optimized with the Paris EVM target. No Foundry or browser download is required.
4. Expand **Testnet setup and escrow deployment** on the dashboard. Deploy the vault through your wallet. The backend never signs or broadcasts using your private key.
5. Set `ESCROW_CONTRACT_ADDRESS` in `.env`, then restart the backend. It checks the deployed runtime bytecode and token against the included contract artifact before preparing transactions or accepting chain state.
6. Add a distinct arbiter to an escrow draft, then create its terms on-chain. Share the invoice with the buyer to approve the exact token amount and fund the order.

The backend indexes state at the configured confirmation depth (`EVM_CONFIRMATIONS=2`). Pending transactions are not treated as funded orders. The immutable order terms include merchant, arbiter, amount, delivery/inspection windows, and a commitment to the sandbox payout account. The sender of `fundOrder` becomes the buyer.

## Escrow rules

The design follows established escrow patterns: locked funds, buyer-controlled acceptance, a bounded inspection period, voluntary refund, and negotiated or arbitrated resolution. Reference: [Kleros Escrow](https://docs.kleros.io/products/escrow). This contract is our implementation; it does not integrate Kleros Court or claim to be an audited copy of that service.

- Default delivery window: **7 days**, beginning when the buyer funds. Configurable from 1 hour to 90 days in the API.
- Default inspection window: **48 hours**, beginning when the merchant marks delivery. Configurable from 1 hour to 30 days.
- Merchant delivery includes a nonzero proof hash. Metadata is stored separately, and must match the confirmed on-chain hash.
- Buyer approval releases the merchant claim. After inspection expires without a dispute, **any wallet** can execute the release transaction.
- If delivery expires while still `FUNDED`, **any wallet** can refund **100% of principal to the original buyer**, with no application fee deducted.
- A merchant can cancel an unfunded, funded, or delivered order. Locked principal is returned to its buyer. Cancellation cannot override a dispute or an already released claim.
- A buyer can dispute during inspection. Release is frozen while disputed.
- Buyer and merchant can jointly approve a split. Either party and the designated arbiter can also resolve. Two distinct matching approvals are required; duplicate votes do not count twice, and another proposal cannot erase an existing candidate's votes.
- Split proceeds go only to the original buyer or the merchant claim. Rounding leaves the remainder with the merchant; conservation of principal is tested.
- The contract has **no admin withdrawal, private-key custody, proxy upgrade, or platform-controlled fund destination**.

Timeouts make transactions eligible; they do not create gas-free autonomous transactions. There is no signing keeper in this build. The interface exposes eligible release/refund actions and anyone can call the contract directly if the application is unavailable.

## Testnet settlement

Escrow release and swap settlement are separate operations. `RELEASED` makes USDC claimable by the merchant while keeping it in the vault. The merchant then requests a fresh Tidepool quote, reviews its payout, and signs `settle` to transfer the claim directly to that quote's deposit address. This avoids a 15-minute quote expiring during a multi-day inspection period. A failed swap refunds to the merchant's Ethereum wallet.

Only the merchant beneficiary can select a settlement deposit. The app verifies the quote's echoed origin asset, amount, refund address and destination against invoice terms. The contract does not verify a provider's cross-chain signature or enforce an external chain's actual payout; merchant-authorized routing and provider settlement receipts are the trust boundary. The backend cannot take or reroute funds on its own.

Tidepool’s sandbox payouts are test USDC or wNEAR on NEAR testnet. This contract is tested locally and has received no external audit.

## Mainnet shielded ZEC checkout

Set `ZPAY_MODE=mainnet` in the backend environment. Leave `EVM_CHAIN_ID` and `ESCROW_TOKEN_ADDRESS` unset to use Ethereum chain ID 1 and Circle USDC. If you set `EVM_RPC_URL`, use an Ethereum mainnet RPC that supports `eth_getLogs`. Set `APP_URL` to the app’s origin and `SECURE_COOKIES=true` for HTTPS. Use a separate deployment for testnet so each instance keeps its own chain and invoices.

1. To create an invoice, sign a login message with your Ethereum wallet and enter a mainnet `u1…` Unified Address containing a Sapling receiver, or a `zs1…` Sapling address. Login and instant invoice creation require no gas. The app validates the checksum and selects the exact Sapling receiver to prevent transparent fallback. If your wallet offers an Orchard-only address, generate or obtain a Sapling-compatible receiving address first. [ZIP 316](https://zips.z.cash/zip-0316) · [ZIP 2006](https://zips.z.cash/zip-2006)
2. For instant checkout, the buyer uses Ethereum mainnet USDC and ETH for gas. Review the live quote, approve the exact USDC amount if needed, then sign the router deposit. The quote includes liquidity and outbound fees and a memo with a minimum ZEC payout. MAYAChain sends failed swaps back to the sending wallet, subject to its refund fees. [MAYAChain router](https://docs.mayaprotocol.com/mayachain-dev-docs/concepts/sending-transactions#evm-chains)
3. For escrow, deploy the included vault against mainnet USDC and set `ESCROW_CONTRACT_ADDRESS` to that mainnet deployment. After release, the merchant can review a quote, claim the USDC to their own Ethereum wallet, and sign the router deposit. MAYAChain’s Ethereum documentation requires deposits from the wallet. Get a fresh quote if it expires during the claim. [MAYAChain contract deposit limits](https://docs.mayaprotocol.com/mayachain-dev-docs/protocol-development/chain-clients/evm-chains#router)
4. Check the payout status and outbound transaction ID in the receipt, then verify receipt in the merchant’s Zcash wallet. The app reports MAYAChain’s observed outbound. Public MAYAChain records and Ethereum swap calldata can expose the payout destination and amount. [Example swap and payout](https://midgard.mayachain.info/v2/actions?txid=088c9f5a6322a68e345bdb686dc65bca1dbbde33029001c314c4e9c19b166c88)

`MAYA_NODE_URL` defaults to the public MAYANode API. The app validates quotes against the configured node’s active vault and the supported Ethereum router. Mainnet transactions use real assets. Keep the default Sepolia mode for test funds. The mainnet implementation was checked with live quotes and simulated payments, with no app-originated mainnet payment broadcast during validation.

## Backend and data

- FastAPI, SQLAlchemy, SQLite locally, and Postgres on Heroku.
- EIP-191 wallet signature sign-in with a single-use 5-minute challenge, 12-hour HttpOnly sessions, and wallet-scoped merchant data.
- Payout and refund validation; Decimal-based amount calculation; exact token allowance for funding.
- Live token/quote/status API integration, deposit QR codes, quote destination checks, and Ethereum calldata preparation.
- Confirmed contract state drives escrow status. Browser requests cannot declare funds received, released, or refunded.
- Private participant evidence, merchant-only ledger/CSV export, and spreadsheet formula neutralization.
- A background synchronizer tracks swaps and escrow even after the buyer closes the browser. It requires RPC/provider availability and does not sign transactions.
- Signed merchant webhooks with deterministic event IDs, retries and idempotency keys. The verifier computes HMAC-SHA256 over `timestamp + '.' + raw_request_body` using the merchant signing secret. Only successful HTTP delivery marks an event delivered; failures retry up to eight times. HTTPS destinations are checked and pinned to public IPs; redirects are not followed.

Webhook secrets are retrieved after sign-in through `/api/account/webhook-secret`. Do not place them in URLs or frontend code. Run one backend process for the included outbox worker; multi-worker deployments should use a separately coordinated worker/outbox lease. Reorg handling currently uses confirmation depth, not a full event journal.

## Heroku

Deployment target: [zpay-shield-prod](https://zpay-shield-prod-fdf8fa8abb54.herokuapp.com), backed by its own Heroku Postgres database. The Basic web dyno is approximately $7/month and Essential-0 Postgres is $5/month, prorated by Heroku. The deployment remains testnet-only.

Use the Python buildpack and a durable Postgres database. This repository also contains `package.json` only for optional contract compilation; do not select the Node buildpack for the application.

```bash
heroku buildpacks:set heroku/python --app zpay-shield-prod
heroku config:set APP_URL=https://zpay-shield-prod-fdf8fa8abb54.herokuapp.com SECURE_COOKIES=true --app zpay-shield-prod
```

Heroku provides `$PORT`; the `Procfile` uses it. The app refuses Heroku startup with SQLite, because a dyno's filesystem is ephemeral. `DATABASE_URL` accepts Heroku's Postgres URL. `.python-version` pins Python 3.13 for deployment. Set `ESCROW_CONTRACT_ADDRESS` after deploying the contract; initial drafts and instant checkout can run before that.

API keys are optional for Tidepool testing. If adding a real NEAR Intents partner key later, verify its fee schedule: the original flat fee assumption is not the complete current provider fee model. User private keys are never backend environment variables.

## Verification

```bash
source .venv/bin/activate
pip install -r requirements-dev.txt
npm run compile
python -m pytest -q
node --check static/app.js
```

Tests execute the compiled contract in Py-EVM, exercise real wallet signatures and FastAPI calls, and verify funding locks, permissionless refunds, inspection release, cancellation, dispute voting, order isolation, immutable terms, settlement, quote expiry, evidence hashes, wallet data isolation, and CSV safety. Tests use locally generated accounts and mocked swap responses; they do not spend your Sepolia funds or prove a real cross-chain payout.

No individual dependency download exceeded 20 MB during this build. Main Python dependencies were already installed; additional EVM tooling and the small Solidity compiler were installed without Foundry, Ganache, a frontend dependency bundle, or a browser download.

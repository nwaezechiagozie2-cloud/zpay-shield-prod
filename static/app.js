'use strict';

const S = { config: null, address: null, tokens: [], dashboard: null, link: null, checkout: null, mode: 'escrow', busy: false };
const app = document.getElementById('app');
const walletButton = document.getElementById('wallet-button');
const dialog = document.getElementById('action-dialog');
const escape = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const short = value => value ? `${value.slice(0, 7)}…${value.slice(-5)}` : 'Not assigned';
const money = value => Number(value || 0).toLocaleString('en-US', {minimumFractionDigits: 2, maximumFractionDigits: 2});
const tag = (state, mode) => `<span class="tag ${['RELEASED','SUCCESS'].includes(state) ? 'success' : ['DISPUTED','FAILED','REFUNDED'].includes(state) ? 'error' : mode === 'escrow' ? 'escrow' : ''}">${escape(state.replaceAll('_',' '))}</span>`;
const date = seconds => seconds ? new Date(seconds * 1000).toLocaleString() : 'Starts after funding';
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

async function api(path, method = 'GET', body) {
  const response = await fetch(path, {method, credentials: 'same-origin', headers: body ? {'Content-Type':'application/json'} : {}, body: body ? JSON.stringify(body) : undefined});
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = Array.isArray(data.detail) ? data.detail.map(x => x.msg).join('; ') : data.detail;
    throw new Error(detail || `Request failed (${response.status}).`);
  }
  return data;
}

let toastTimer;
function toast(message, error = false) {
  const element = document.getElementById('toast');
  element.textContent = message; element.className = 'toast' + (error ? ' error' : ''); element.hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => element.hidden = true, error ? 9000 : 6000);
}

function updateWallet() {
  walletButton.textContent = S.address ? `${short(S.address)} · Disconnect` : 'Connect wallet';
}

async function ensureNetwork() {
  if (!window.ethereum) throw new Error('Install MetaMask or Rabby to sign Ethereum Sepolia transactions.');
  const chain = await window.ethereum.request({method:'eth_chainId'});
  const target = '0x' + S.config.chain_id.toString(16);
  if (chain.toLowerCase() !== target) await window.ethereum.request({method:'wallet_switchEthereumChain', params:[{chainId:target}]});
}

async function connect() {
  if (S.address) {
    await api('/api/auth/logout', 'POST'); S.address = null; S.dashboard = null; updateWallet(); await loadRoute(); return;
  }
  await ensureNetwork();
  const accounts = await window.ethereum.request({method:'eth_requestAccounts'});
  const address = accounts[0].toLowerCase();
  const challenge = await api('/api/auth/challenge', 'POST', {address});
  const messageHex = '0x' + Array.from(new TextEncoder().encode(challenge.message), byte => byte.toString(16).padStart(2,'0')).join('');
  const signature = await window.ethereum.request({method:'personal_sign', params:[messageHex, address]});
  const verified = await api('/api/auth/verify', 'POST', {nonce:challenge.nonce, signature});
  S.address = verified.address; updateWallet(); toast('Wallet connected. Sign-in does not transfer funds.'); await loadRoute();
}

function requireWallet() {
  if (!S.address) throw new Error('Connect your wallet to continue.');
}

function ask(title, content, confirmLabel = 'Continue in wallet') {
  document.getElementById('dialog-title').textContent = title;
  document.getElementById('dialog-content').innerHTML = content;
  document.getElementById('dialog-confirm').textContent = confirmLabel;
  dialog.returnValue = '';
  dialog.showModal();
  return new Promise(resolve => {
    dialog.addEventListener('close', () => {
      const inputs = Object.fromEntries(Array.from(dialog.querySelectorAll('input,textarea')).map(input => [input.name, input.value]));
      resolve(dialog.returnValue === 'confirm' ? inputs : null);
    }, {once:true});
  });
}

async function sendTransaction(tx) {
  await ensureNetwork();
  const accounts = await window.ethereum.request({method:'eth_accounts'});
  if (accounts[0]?.toLowerCase() !== S.address) throw new Error('Your active wallet changed. Disconnect and sign in again.');
  const {chainId, ...request} = tx;
  return window.ethereum.request({method:'eth_sendTransaction', params:[request]});
}

async function waitReceipt(hash) {
  for (let i = 0; i < 120; i++) {
    const receipt = await api('/api/transactions/' + hash);
    if (receipt.confirmed) {
      if (!receipt.success) throw new Error('Transaction reverted. No escrow state change was confirmed.');
      return receipt;
    }
    if (i % 5 === 0) toast(`Waiting for confirmation: ${short(hash)} (${receipt.confirmations} confirmed blocks)`);
    await sleep(2500);
  }
  throw new Error(`Transaction is still pending. You can refresh later. Hash: ${hash}`);
}

async function loadTokens() {
  if (S.tokens.length) return;
  S.tokens = (await api('/api/tokens')).tokens;
}

function creationForm() {
  return `<section class="panel" id="create-link">
    <div class="panel-heading"><h2>Create a payment link</h2><p class="hint">One invoice. Clear terms. Your payout address.</p></div>
    <div class="segmented" aria-label="Checkout mode"><button type="button" data-mode="escrow" class="${S.mode === 'escrow' ? 'active' : ''}">Protected escrow</button><button type="button" data-mode="instant" class="${S.mode === 'instant' ? 'active' : ''}">Instant checkout</button></div>
    <form id="create-form">
      <div class="fields"><div class="field"><label for="title">Invoice title</label><input id="title" name="title" required minlength="2" maxlength="160" placeholder="Design project — first milestone"></div><div class="field"><label for="amount">Amount (USD)</label><input id="amount" name="amount_usd" type="number" min="0.01" max="1000000" step="0.01" value="1.00" required></div></div>
      <div class="field"><label for="payout">NEAR testnet payout account</label><input id="payout" name="payout_address" class="mono" placeholder="your-account.testnet" required><p class="hint">Sandbox swaps settle into test USDC or wNEAR.</p></div>
      <div id="escrow-fields" ${S.mode !== 'escrow' ? 'hidden' : ''}>
        <div class="fields"><div class="field"><label for="delivery-days">Delivery window (days)</label><input id="delivery-days" name="delivery_days" type="number" value="7" min="1" max="90"></div><div class="field"><label for="inspection-hours">Inspection window (hours)</label><input id="inspection-hours" name="inspection_hours" type="number" value="48" min="1" max="720"></div></div>
        <div class="field"><label for="arbiter">Arbiter wallet <span class="muted">· optional for drafts</span></label><input id="arbiter" name="arbiter" class="mono" placeholder="0x…"><p class="hint">Add a separate arbiter before creating the escrow on-chain.</p></div>
        <div class="notice neutral">USDC stays locked during delivery. The buyer can approve, dispute, or reclaim funds after a missed deadline.</div>
      </div>
      <details class="field"><summary class="muted">Optional settings</summary><div class="field"><label for="zcash">Future shielded Zcash receiving address</label><input id="zcash" name="zcash_address" placeholder="u1…" class="mono"><p class="hint">Saved for later. This build settles on NEAR testnet.</p></div><div class="field"><label for="webhook">Merchant webhook URL</label><input id="webhook" name="webhook_url" placeholder="https://your-store.com/webhooks/zpay"></div></details>
      <div id="form-error" class="error-text" role="alert"></div>
      <button class="button primary full" type="submit">${S.address ? S.mode === 'escrow' ? 'Create escrow draft ↗' : 'Create payment link ↗' : 'Connect wallet to create a link'}</button>
    </form></section>`;
}

function orderCard(link) {
  return `<article class="order-card"><div class="row between"><span class="tag ${link.mode === 'escrow' ? 'escrow' : ''}">${link.mode === 'escrow' ? 'Protected escrow' : 'Instant'}</span>${tag(link.state,link.mode)}</div><h3 class="card-title">${escape(link.title)}</h3><div class="hint mono">${escape(link.id)}</div><div class="card-amount">$${money(link.amount_usd)}</div><div class="card-bottom"><a class="text-link" href="/pay/${encodeURIComponent(link.id)}" data-nav>Open invoice ↗</a><button class="link-button" data-copy="${escape(location.origin + '/pay/' + link.id)}">Copy link</button></div></article>`;
}

function renderDashboard() {
  const data = S.dashboard || {links:[], participating:[], ledger:[], webhooks:[], stats:{links:0, locked_usdc:'0', settled_count:0}};
  app.innerHTML = `<section class="hero"><div><span class="eyebrow">Stablecoin escrow. Clear delivery terms.</span><h1>Pay with confidence.<br><em>Get paid on delivery.</em></h1><p class="intro">Create a crypto checkout with clear delivery terms. Keep USDC stable in escrow until the work is approved, then settle to your payout wallet.</p><div class="benefits"><span>Non-custodial escrow</span><span>Deadline refunds</span><span>Clear dispute rules</span></div><div class="stats"><div><div class="stat-label">USDC protected</div><div class="stat-value gold">${money(data.stats.locked_usdc)}</div></div><div><div class="stat-label">Payment links</div><div class="stat-value">${data.stats.links}</div></div><div><div class="stat-label">Settled payments</div><div class="stat-value">${data.stats.settled_count}</div></div></div></div>${creationForm()}</section>
    <section class="section" id="orders"><div class="section-head"><div><h2>Your orders</h2><p>Track funding, delivery, inspection, and settlement.</p></div><button class="button secondary small" data-refresh>Refresh ↻</button></div>${data.links.length ? `<div class="orders-grid">${data.links.map(orderCard).join('')}</div>` : `<div class="empty">${S.address ? 'Your first payment link will appear here.' : 'Connect your wallet to see your invoices and protected orders.'}</div>`}</section>
    ${data.participating.length ? `<section class="section"><div class="section-head"><h2>Orders you participate in</h2></div><div class="orders-grid">${data.participating.map(orderCard).join('')}</div></section>` : ''}
    <section class="section" id="settlements"><div class="section-head"><div><h2>Settlement ledger</h2><p>Swap receipts are tracked independently from escrow release.</p></div>${S.address ? '<a href="/api/ledger.csv" class="button secondary small">Export CSV ↓</a>' : ''}</div>${data.ledger.length ? `<div class="table-wrap"><table><thead><tr><th>Invoice</th><th>Paid</th><th>Settled output</th><th>Status</th><th>Deposit</th></tr></thead><tbody>${data.ledger.map(row=>`<tr><td class="mono">${escape(row.link_id)}</td><td class="mono">${escape(row.amount_in_formatted)} ${escape(row.origin_symbol)}</td><td class="mono">${escape(row.amount_out_formatted)} ${row.destination_asset.includes('wnear') ? 'wNEAR' : 'USDC'}</td><td>${tag(row.status)}</td><td class="mono">${escape(short(row.deposit_address))}</td></tr>`).join('')}</tbody></table></div>` : '<div class="empty">Confirmed swap receipts will appear here.</div>'}</section>
    ${data.webhooks.length ? `<section class="section"><div class="section-head"><h2>Webhook delivery</h2><button class="button secondary small" data-webhook-secret>Show signing secret</button></div><div class="table-wrap"><table><thead><tr><th>Event</th><th>Status</th><th>Attempts</th></tr></thead><tbody>${data.webhooks.map(row=>`<tr><td>${escape(row.event)}</td><td>${row.delivered ? 'Delivered' : row.attempts >= 8 ? 'Failed after retries' : 'Pending retry'}${row.status_code !== null ? ` · HTTP ${row.status_code}` : ''}</td><td>${row.attempts}</td></tr>`).join('')}</tbody></table></div></section>` : ''}
    <section class="setup"><details><summary>Testnet setup and escrow deployment</summary><p>Current network: Ethereum Sepolia. Your connected account can deploy the vault. Buyer, merchant, and arbiter must be separate accounts for a funded escrow.</p><p>Escrow contract: <span class="mono">${escape(S.config.contract_address || 'Not configured yet')}</span></p><p>Tidepool test USDC: <span class="mono">${escape(S.config.token_address)}</span></p><div class="row wrap"><button class="button secondary small" data-deploy>Deploy escrow from wallet</button><a class="text-link" href="${escape(S.config.faucet_url)}" target="_blank" rel="noopener noreferrer">Get Tidepool test tokens ↗</a></div><p>After deployment, set ESCROW_CONTRACT_ADDRESS in your root .env or Heroku config, then restart the backend. A fresh quote is signed by the merchant when settling released USDC.</p><div id="deployment-result"></div><p>Live shielded ZEC payouts require a verified provider route. No mainnet payments are enabled in this build.</p></details></section>`;
}

function invoiceSummary(link) {
  return `<aside class="invoice"><span class="tag ${link.mode === 'escrow' ? 'escrow' : ''}">${link.mode === 'escrow' ? 'Buyer protection included' : 'Instant crypto checkout'}</span><h1>${escape(link.title)}</h1><div class="invoice-amount">$${money(link.amount_usd)}</div><p class="muted">${link.mode === 'escrow' ? 'Held in USDC until approved or resolved.' : 'Converted and paid to the merchant on deposit.'}</p><dl class="invoice-meta"><div><dt>Merchant signing wallet</dt><dd>${escape(short(link.merchant))}</dd></div><div><dt>Sandbox payout</dt><dd>${escape(link.payout_address)}</dd></div>${link.mode === 'escrow' ? `<div><dt>Delivery window</dt><dd>${link.delivery_seconds / 86400} days after funding</dd></div><div><dt>Inspection window</dt><dd>${link.inspection_seconds / 3600} hours after delivery</dd></div><div><dt>Arbiter</dt><dd>${escape(short(link.arbiter))}</dd></div>` : ''}<div><dt>Application swap fee</dt><dd>${S.config.fee_bps / 100}% · charged only on settlement</dd></div></dl><div class="notice neutral">Testnet funds only. Sandbox settlement is into NEAR testnet USDC/wNEAR.</div></aside>`;
}

const stateDescriptions = {
  CREATED:'The invoice is ready. Funding becomes available after the merchant creates the order on-chain.',
  FUNDED:'The buyer’s USDC is locked. The delivery deadline is now running.',
  DELIVERED:'Delivery has been submitted. The buyer can approve or open a dispute during inspection.',
  RELEASED:'Inspection or a resolution released the merchant’s claim. The merchant can now sign a fresh settlement swap.',
  REFUNDED:'The order was cancelled, expired, or resolved with a full buyer refund.',
  DISPUTED:'Auto-release is paused. Submit evidence and agree on a split, or resolve with the arbiter.'
};
const actionNames = {create:'Create escrow on-chain',fund:'Lock USDC in escrow',deliver:'Mark as delivered',approve:'Approve & release',release:'Release after inspection',refund:'Claim deadline refund',cancel:'Cancel & refund',dispute:'Open dispute',vote:'Propose / approve split',settle:'Settle to payout wallet'};

function escrowPanel(link) {
  const sequence = ['CREATED','FUNDED','DELIVERED','RELEASED'];
  const progress = sequence.indexOf(link.state);
  return `<section class="panel"><div class="row between"><h2>Protected checkout</h2>${tag(link.state,'escrow')}</div><div class="timeline">${sequence.map((state,i)=>`<div class="timeline-step ${i <= progress ? 'done' : ''}"><span class="step-dot">${i+1}</span>${state.toLowerCase()}</div>`).join('')}</div><h3 class="status-title">${escape(link.state.toLowerCase().replace(/^./,x=>x.toUpperCase()))}</h3><p class="muted">${stateDescriptions[link.state]}</p>
    ${!S.config.escrow_configured ? '<div class="notice">The merchant can keep this as a draft while the testnet escrow contract is being deployed.</div>' : ''}
    ${!link.arbiter && link.state === 'CREATED' ? '<div class="notice">Add an arbiter wallet before creating the order on-chain.</div>' : ''}
    ${link.state === 'CREATED' && S.address === link.merchant ? '<div class="notice neutral">You’re viewing this as the merchant. Open the invoice with a separate buyer account to fund it.</div>' : ''}
    ${link.delivery_deadline ? `<div class="receipt-row"><span class="muted">Delivery deadline</span><span>${date(link.delivery_deadline)}</span></div>` : ''}
    ${link.inspection_deadline ? `<div class="receipt-row"><span class="muted">Inspection deadline</span><span>${date(link.inspection_deadline)}</span></div>` : ''}
    ${link.buyer ? `<div class="receipt-row"><span class="muted">Buyer</span><span>${escape(short(link.buyer))}</span></div>` : ''}
    ${BigInt(link.merchant_claim || '0') > 0n ? `<div class="receipt-row"><span class="muted">Merchant claim</span><span>${money(Number(link.merchant_claim) / 1e6)} USDC</span></div>` : ''}
    ${BigInt(link.buyer_refund || '0') > 0n ? `<div class="receipt-row"><span class="muted">Returned to buyer</span><span>${money(Number(link.buyer_refund) / 1e6)} USDC</span></div>` : ''}
    <div class="actions">${!S.address ? '<button class="button primary" data-connect>Connect wallet to continue</button>' : link.actions.filter(x=>!['evidence'].includes(x)).map(action=>`<button class="button ${['cancel','dispute'].includes(action) ? 'danger' : 'primary'}" data-action="${action}" ${!S.config.escrow_configured ? 'disabled' : ''}>${actionNames[action]}</button>`).join('')}${link.state === 'CREATED' && !link.onchain && S.address === link.merchant ? '<button class="button secondary" data-arbiter>Set arbiter</button>' : ''}</div>
    ${S.config.escrow_configured && S.address ? '<button class="link-button" data-sync>Refresh on-chain state ↻</button>' : ''}
    <p class="hint">Timeout release and refunds are permissionless transactions. Execution still requires a wallet transaction and gas.</p>
    <div id="evidence-list"></div>
    ${link.actions.includes('evidence') ? '<form id="evidence-form"><div class="field"><label for="evidence-content">Dispute evidence</label><textarea id="evidence-content" name="content" maxlength="4000" required placeholder="Describe the issue, paste a tracking reference, or add a deliverable URL."></textarea></div><button class="button secondary" type="submit">Submit evidence</button></form>' : ''}
    ${S.checkout ? swapReceipt(S.checkout) : ''}
  </section>`;
}

function instantPanel(link) {
  if (S.checkout) return `<section class="panel"><h2>Payment status</h2>${swapReceipt(S.checkout)}<div class="actions"><button class="button secondary" data-new-quote>New payment quote</button></div></section>`;
  const tokens = S.tokens.filter(token=>['eth','near','base','arb','bsc','aurora','sol'].includes(token.blockchain));
  return `<section class="panel"><h2>Choose your payment</h2><p class="muted">Request a live quote, then send the exact amount before it expires.</p>${!tokens.length ? '<div class="notice">Token list is unavailable. Refresh to retry the provider.</div>' : ''}<form id="quote-form"><div class="field"><label for="token">Payment token and network</label><select id="token" name="origin_asset">${tokens.map(token=>`<option value="${escape(token.assetId)}" ${token.blockchain === 'eth' && token.symbol === 'USDC' ? 'selected' : ''}>${escape(token.symbol)} · ${escape(token.blockchain === 'eth' ? 'Ethereum Sepolia' : token.blockchain + ' testnet')}</option>`).join('')}</select></div><div class="field"><label for="refund">Your source-network refund address</label><input id="refund" name="refund_address" class="mono" value="${escape(S.address || '')}" required><p class="hint">Refunds return to this wallet if the swap fails.</p></div><div class="notice neutral">Application fee: ${S.config.fee_bps / 100}%. Provider fees and spread are reflected in the quoted output. Your wallet calculates network gas before confirmation.</div><button class="button primary full" type="submit">${S.address ? 'Get live payment quote' : 'Connect wallet to get a quote'}</button></form></section>`;
}

function swapReceipt(session) {
  const success = session.status === 'SUCCESS';
  const terminal = ['SUCCESS','REFUNDED','FAILED'].includes(session.status);
  const required = session.upstream_status?.quoteResponse?.quote?.minAmountIn;
  const deposited = session.upstream_status?.swapDetails?.depositedAmount;
  const shortfall = required && deposited && BigInt(required) > BigInt(deposited) ? BigInt(required) - BigInt(deposited) : null;
  return `<div class="invoice-meta"><div class="row between"><h3>${success ? 'Settlement confirmed' : 'Swap ' + session.status.toLowerCase().replaceAll('_',' ')}</h3>${tag(session.status)}</div><div class="receipt-row"><span class="muted">Deposit amount</span><span>${escape(session.amount_in_formatted)} ${escape(session.origin_symbol)}</span></div><div class="receipt-row"><span class="muted">${success ? 'Settled output' : 'Quoted output'}</span><span>${escape(session.amount_out_formatted)} ${session.destination_asset.includes('wnear') ? 'wNEAR' : 'USDC'}</span></div>${!terminal ? `<div class="receipt-row"><span class="muted">Quote expires</span><span>${escape(new Date(session.deadline).toLocaleString())}</span></div><div class="deposit-qr"><img src="/api/status/${encodeURIComponent(session.deposit_address)}/qr.svg" alt="Deposit address QR code" width="180" height="180"></div><div class="copybox">${escape(session.deposit_address)}</div><button class="link-button" data-copy="${escape(session.deposit_address)}">Copy deposit address</button>${shortfall ? `<div class="notice error">Deposit shortfall: ${escape(shortfall.toString())} base units. Send the remaining amount to the same address before expiry.</div>` : ''}${session.purpose === 'instant' && session.status === 'PENDING_DEPOSIT' && new Date(session.deadline) > new Date() && session.origin_blockchain === 'eth' ? '<div class="actions"><button class="button primary" data-send-instant>Send from connected wallet</button></div>' : ''}<form id="tx-form"><div class="field"><label for="tx-hash">Already sent? Submit transaction hash</label><input id="tx-hash" name="tx_hash" class="mono" required placeholder="0x…"></div><button class="button secondary small">Submit transaction</button></form>` : `<p class="muted">${success ? 'The provider confirmed payment to the NEAR testnet destination.' : 'This quote is finished. Check your refund wallet for returned funds.'}</p>`}</div>`;
}

async function renderCheckout() {
  const link = S.link;
  app.innerHTML = `<a class="checkout-back" href="/" data-nav>← Merchant dashboard</a><div class="checkout-layout">${invoiceSummary(link)}${link.mode === 'escrow' ? escrowPanel(link) : instantPanel(link)}</div>`;
  if (S.address && [link.merchant,link.buyer,link.arbiter].includes(S.address) && link.mode === 'escrow') {
    const data = await api(`/api/links/${link.id}/evidence`).catch(()=>({evidence:[]}));
    const target = document.getElementById('evidence-list');
    if (target) target.innerHTML = data.evidence.map(entry=>`<article class="evidence-entry"><div class="row between"><span class="tag">${escape(entry.kind)}</span><span class="hint mono">${escape(short(entry.author))}</span></div><p>${escape(entry.content)}</p><div class="hint mono">Proof ${escape(short(entry.digest))}</div></article>`).join('');
  }
}

async function loadRoute() {
  const match = location.pathname.match(/^\/pay\/([^/]+)\/?$/);
  if (match) {
    const id = decodeURIComponent(match[1]);
    S.link = (await api('/api/links/' + encodeURIComponent(id))).link;
    if (S.link.mode === 'instant') await loadTokens().catch(error=>toast(error.message,true));
    const key = `zpay:${S.address}:${id}`;
    const saved = S.address && localStorage.getItem(key);
    S.checkout = saved ? (await api('/api/status/' + encodeURIComponent(saved)).catch(()=>({session:null}))).session : null;
    await renderCheckout();
  } else {
    S.link = null; S.checkout = null;
    S.dashboard = S.address ? await api('/api/links') : null;
    renderDashboard();
    if (location.hash) document.querySelector(location.hash)?.scrollIntoView();
  }
}

async function saveCheckout(session) {
  S.checkout = session; localStorage.setItem(`zpay:${S.address}:${S.link.id}`,session.deposit_address); await renderCheckout();
}

async function runAction(action) {
  requireWallet(); const link = S.link;
  const explanation = {
    create:'Create the agreed terms on Ethereum Sepolia. This does not fund the invoice.',
    fund:`Approve exactly ${link.amount_usd} USDC, then lock it in the escrow vault. Neither party can withdraw it during fulfillment.`,
    approve:'Release the merchant claim. The merchant can then sign a settlement swap. This approval cannot be undone.',
    release:'Inspection has expired without a dispute. Execute the release so the merchant can settle.',
    refund:'Return the entire escrow amount to the original buyer wallet. The merchant missed the delivery deadline.',
    cancel:'Cancel this order. Any locked USDC is returned to the original buyer wallet.',
    dispute:'Freeze inspection release and open a dispute. Two distinct parties must approve a resolution.',
    deliver:'Submit delivery evidence. Its hash will be committed on-chain and the inspection window will begin.',
    vote:'Choose the portion returned to the buyer. A second matching vote from another party is required. Buyer and merchant can agree mutually; either can also agree with the arbiter.',
    settle:'Request a fresh swap quote and transfer your released USDC directly from the vault to its deposit address. Swap failure returns funds to your Ethereum wallet.'
  };
  const extra = action === 'deliver' ? '<div class="field"><label for="proof">Delivery proof</label><textarea id="proof" name="proof" maxlength="4000" required placeholder="Tracking ID, deliverable URL, or SHA-256 file hash"></textarea></div>' : action === 'vote' ? '<div class="field"><label for="buyer-percent">Buyer refund (%)</label><input id="buyer-percent" name="buyer_percent" type="number" min="0" max="100" step="0.01" value="100" required></div>' : '';
  const confirmed = await ask(actionNames[action], `<p>${escape(explanation[action])}</p>${extra}<p>Amount: <strong>${escape(link.amount_usd)} USDC</strong>. Network gas is paid in Sepolia ETH and shown by your wallet.</p>`);
  if (!confirmed) return;
  const body = {action, proof:confirmed.proof || '', buyer_bps:Math.round(Number(confirmed.buyer_percent || '0') * 100)};
  let quote;
  if (action === 'settle') {
    await loadTokens();
    const token = S.tokens.find(t=>t.blockchain === 'eth' && t.contractAddress?.toLowerCase() === S.config.token_address.toLowerCase());
    if (!token) throw new Error('The escrow token is not present in the provider token list.');
    quote = (await api(`/api/links/${link.id}/quote`,'POST',{origin_asset:token.assetId,refund_address:S.address})).session;
    body.deposit_address = quote.deposit_address;
    const accepted = await ask('Review settlement quote', `<div class="receipt-row"><span>Input</span><span>${escape(quote.amount_in_formatted)} USDC</span></div><div class="receipt-row"><span>Quoted payout</span><span>${escape(quote.amount_out_formatted)} test USDC</span></div><p>Provider fees and spread are included in the output. The destination is ${escape(link.payout_address)}. Network gas is shown by your wallet.</p>`);
    if (!accepted) return;
  }
  let prepared = await api(`/api/links/${link.id}/transaction`, 'POST', body);
  if (prepared.approval) {
    toast('First approve the exact USDC amount in your wallet.');
    await waitReceipt(await sendTransaction(prepared.approval));
    prepared = await api(`/api/links/${link.id}/transaction`, 'POST', body);
  }
  const hash = await sendTransaction(prepared.transaction);
  await waitReceipt(hash);
  S.link = (await api(`/api/links/${link.id}/sync`,'POST')).link;
  if (action === 'deliver') await api(`/api/links/${link.id}/evidence`,'POST',{kind:'delivery',content:body.proof});
  if (quote) {
    await api(`/api/status/${encodeURIComponent(quote.deposit_address)}/submit`,'POST',{tx_hash:hash}).catch(()=>{});
    await saveCheckout(quote);
  }
  await renderCheckout(); toast('Transaction confirmed on Ethereum Sepolia.');
}

document.addEventListener('click', async event => {
  const button = event.target.closest('button,a'); if (!button) return;
  if (button.matches('[data-nav]')) {
    event.preventDefault(); history.pushState({},'',button.getAttribute('href')); await loadRoute().catch(error=>toast(error.message,true)); return;
  }
  if (button.dataset.mode) {
    S.mode = button.dataset.mode;
    document.querySelectorAll('[data-mode]').forEach(item=>item.classList.toggle('active',item.dataset.mode === S.mode));
    document.getElementById('escrow-fields').hidden = S.mode !== 'escrow';
    document.querySelector('#create-form button[type="submit"]').textContent = S.address ? S.mode === 'escrow' ? 'Create escrow draft ↗' : 'Create payment link ↗' : 'Connect wallet to create a link'; return;
  }
  if (button.dataset.copy) {
    await navigator.clipboard.writeText(button.dataset.copy).then(()=>toast('Copied to clipboard.')).catch(()=>toast('Clipboard unavailable. Select and copy the address manually.',true)); return;
  }
  if (S.busy) return;
  S.busy = true; button.disabled = true;
  try {
    if (button === walletButton || button.hasAttribute('data-connect')) await connect();
    else if (button.hasAttribute('data-refresh')) await loadRoute();
    else if (button.hasAttribute('data-sync')) {S.link = (await api(`/api/links/${S.link.id}/sync`,'POST')).link; await renderCheckout();}
    else if (button.dataset.action) await runAction(button.dataset.action);
    else if (button.hasAttribute('data-arbiter')) {
      const value = await ask('Set arbiter wallet','<p>The arbiter must be different from the merchant and the eventual buyer.</p><div class="field"><label for="arbiter-address">Ethereum arbiter address</label><input id="arbiter-address" name="address" required placeholder="0x…"></div>','Save arbiter');
      if (value) {S.link = (await api(`/api/links/${S.link.id}/arbiter`,'PATCH',value)).link; await renderCheckout();}
    } else if (button.hasAttribute('data-new-quote')) {
      localStorage.removeItem(`zpay:${S.address}:${S.link.id}`); S.checkout = null; await renderCheckout();
    } else if (button.hasAttribute('data-send-instant')) {
      const confirmation = await ask('Confirm instant payment',`<p>Send ${escape(S.checkout.amount_in_formatted)} ${escape(S.checkout.origin_symbol)} to this payment’s deposit address. Network gas is shown by your wallet. This instant payment has no delivery escrow.</p>`);
      if (confirmation) {
        const prepared = await api(`/api/status/${encodeURIComponent(S.checkout.deposit_address)}/transaction`,'POST');
        const hash = await sendTransaction(prepared.transaction); await waitReceipt(hash);
        const data = await api(`/api/status/${encodeURIComponent(S.checkout.deposit_address)}/submit`,'POST',{tx_hash:hash}); await saveCheckout(data.session);
      }
    } else if (button.hasAttribute('data-deploy')) {
      requireWallet();
      const confirmed = await ask('Deploy testnet escrow','<p>Deploy the compiled ZPay escrow vault on Ethereum Sepolia using Tidepool test USDC. Your wallet will show the deployment gas cost.</p>');
      if (confirmed) {
        const prepared = await api('/api/escrow/deployment','POST');
        const receipt = await waitReceipt(await sendTransaction(prepared.transaction));
        const target = document.getElementById('deployment-result');
        if (target) { const code = document.createElement('code'); code.textContent = `ESCROW_CONTRACT_ADDRESS=${receipt.contract_address}`; target.replaceChildren(code); }
        toast(`Escrow deployed: ${receipt.contract_address}. Set this address in backend configuration and restart.`);
      }
    } else if (button.hasAttribute('data-webhook-secret')) {
      const data = await api('/api/account/webhook-secret');
      await ask('Webhook signing secret',`<p>Use this server-side secret to verify X-ZPay-Signature. Keep it private.</p><div class="copybox">${escape(data.secret)}</div>`,'Close');
    }
  } catch (error) {toast(error.message || 'Wallet request cancelled.',true);}
  finally {S.busy = false; button.disabled = false;}
});

document.addEventListener('submit', async event => {
  const form = event.target;
  if (!['create-form','quote-form','evidence-form','tx-form'].includes(form.id)) return;
  event.preventDefault(); if (S.busy) return;
  S.busy = true; const submit = form.querySelector('button[type="submit"],button'); submit.disabled = true;
  try {
    if (!S.address) {S.busy = false; await connect(); return;}
    const data = Object.fromEntries(new FormData(form));
    if (form.id === 'create-form') {
      const payload = {title:data.title, amount_usd:data.amount_usd, payout_address:data.payout_address.trim(), mode:S.mode, arbiter:data.arbiter.trim() || null, zcash_address:data.zcash_address.trim() || null, webhook_url:data.webhook_url.trim() || null, delivery_seconds:Number(data.delivery_days) * 86400, inspection_seconds:Number(data.inspection_hours) * 3600};
      const created = await api('/api/links','POST',payload);
      toast('Invoice created. Copy its link or open the checkout.');
      await loadRoute();
      const confirmation = await ask('Payment link created',`<div class="copybox">${escape(location.origin + created.pay_url)}</div><p>${S.mode === 'escrow' ? 'This is a draft. Create the on-chain order when your arbiter account is ready.' : 'Your instant checkout is ready for a live testnet quote.'}</p>`,'Open checkout');
      if (confirmation) {history.pushState({},'',created.pay_url); await loadRoute();}
    } else if (form.id === 'quote-form') {
      const quoted = await api(`/api/links/${S.link.id}/quote`,'POST',data); await saveCheckout(quoted.session);
    } else if (form.id === 'evidence-form') {
      await api(`/api/links/${S.link.id}/evidence`,'POST',{kind:'dispute',content:data.content}); await renderCheckout(); toast('Evidence submitted.');
    } else if (form.id === 'tx-form') {
      const updated = await api(`/api/status/${encodeURIComponent(S.checkout.deposit_address)}/submit`,'POST',data); await saveCheckout(updated.session);
    }
  } catch (error) {
    const target = document.getElementById('form-error'); if (form.id === 'create-form' && target) target.textContent = error.message;
    toast(error.message,true);
  } finally {S.busy = false; submit.disabled = false;}
});

window.addEventListener('popstate',()=>loadRoute().catch(error=>toast(error.message,true)));
window.ethereum?.on?.('accountsChanged',async()=>{
  await api('/api/auth/logout','POST').catch(()=>{}); S.address = null; S.dashboard = null; updateWallet(); await loadRoute(); toast('Wallet changed. Connect again to sign in with this account.');
});

async function init() {
  const [config, auth] = await Promise.all([api('/api/config'), api('/api/auth/me')]);
  S.config = config; S.address = auth.address;
  if (S.address && window.ethereum) {
    const accounts = await window.ethereum.request({method:'eth_accounts'});
    if (accounts[0]?.toLowerCase() !== S.address) {await api('/api/auth/logout','POST'); S.address = null;}
  }
  updateWallet(); await loadRoute();
  setInterval(async()=>{
    if (S.busy || !S.link || !S.address || ['INPUT','TEXTAREA','SELECT'].includes(document.activeElement.tagName) || dialog.open) return;
    try {
      if (S.config.escrow_configured && S.link.mode === 'escrow') S.link = (await api(`/api/links/${S.link.id}/sync`,'POST')).link;
      if (S.checkout && !['SUCCESS','REFUNDED','FAILED'].includes(S.checkout.status)) S.checkout = (await api('/api/status/' + encodeURIComponent(S.checkout.deposit_address))).session;
      await renderCheckout();
    } catch (error) {toast(error.message,true);}
  },15000);
}
init().catch(error=>{app.innerHTML = `<div class="loading"><h2>Workspace unavailable</h2><p>${escape(error.message)}</p><button class="button secondary" data-refresh>Retry</button></div>`;toast(error.message,true);});

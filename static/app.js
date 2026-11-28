'use strict';

const S = { config: null, address: null, tokens: [], dashboard: null, link: null, checkout: null, mode: 'escrow', busy: false };
const app = document.getElementById('app');
const walletButton = document.getElementById('wallet-button');
const walletLabel = document.getElementById('wallet-label');
const walletAddress = document.getElementById('wallet-address');
const dialog = document.getElementById('action-dialog');
const escape = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const short = value => value ? `${value.slice(0, 7)}…${value.slice(-5)}` : 'Not assigned';
const money = value => Number(value || 0).toLocaleString('en-US', {minimumFractionDigits: 2, maximumFractionDigits: 2});
const date = seconds => new Date(seconds * 1000).toLocaleString();
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const assetSymbol = asset => asset === 'ZEC.ZEC' ? 'ZEC' : asset.includes('wnear') ? 'wNEAR' : 'USDC';
const terminalSwapStates = ['SUCCESS', 'REFUNDED', 'FAILED'];

function tag(label, state) {
  const tone = ['RELEASED', 'SUCCESS'].includes(state) ? 'success' : ['DISPUTED', 'FAILED'].includes(state) ? 'error' : '';
  return `<span class="tag ${tone}">${escape(label)}</span>`;
}

const fieldMessages = {
  title: 'Enter a name for the payment.',
  amount_usd: 'Enter a payment amount from 0.01 to 1,000,000 with up to two decimal places.',
  payout_address: 'Check the receiving wallet address and try again.',
  arbiter: 'Enter the reviewer’s Ethereum wallet address.',
  delivery_seconds: 'Enter a delivery time from 1 to 90 days.',
  inspection_seconds: 'Enter a review time from 1 to 720 hours.',
  webhook_url: 'Check the link for store updates.',
  content: 'Enter at least three characters and keep your note under 4,000 characters.',
  tx_hash: 'Copy the full payment reference from your wallet.',
};

const paymentErrors = [
  [/Arbiter must be a different|Add a distinct arbiter|distinct arbiter address/, 'Choose a reviewer with a different wallet from the buyer and seller.'],
  [/undeployed drafts/, 'You can change the reviewer while the invoice is a draft.'],
  [/valid nonzero Ethereum address/, 'Enter a valid Ethereum wallet address.'],
  [/NEAR testnet account|NEAR testnet payout/, 'Use a NEAR testnet wallet address.'],
  [/refund addresses|refundTo is not valid/, 'Use a refund address on the same network as your payment.'],
  [/Sapling|Zcash address|Unified Address/, 'Check your Zcash receiving address. Your wallet may offer a compatible address starting with zs1.'],
  [/Webhooks require|Webhook hostname|Webhook destinations/, 'Use a public HTTPS link for store updates.'],
  [/valid transaction hash|Invalid Ethereum transaction hash/, 'Check the payment reference you copied from your wallet.'],
  [/Quote has expired|quote expired|Quote is expired|vault rotated/i, 'The payment amount has expired or changed. Check the invoice before trying again.'],
  [/already has a deposit|different deposit transaction|transaction is already tracked/, 'There’s already a payment being checked. Refresh the page to see its status.'],
  [/not visible on Ethereum yet/, 'We haven’t seen your payment yet. Wait a moment, then try the same payment reference.'],
  [/does not match the quoted|amount does not match the released/, 'The payment details have changed. Refresh and check the amount again.'],
  [/Choose an asset|escrow token on Ethereum Sepolia/, 'Choose the payment currency shown on the invoice.'],
  [/merchant can settle|Merchant wallet required/, 'Connect the seller’s wallet to continue.'],
  [/must release escrow first|Claim released USDC|Claim the released USDC/, 'The seller can continue after the held payment is released.'],
  [/Evidence is only visible|participants in an open dispute/, 'Only the people involved in the order can share or see these details.'],
  [/delivery metadata|delivery evidence before/i, 'Check the delivery details and try again after your wallet confirmation.'],
  [/action is not available|order terms do not match/i, 'This step isn’t available right now. Refresh the order and check which wallet is connected.'],
  [/deployment is not configured|configured escrow bytecode|token does not match configured|requires a 6-decimal/i, 'Buyer protection is unavailable right now.'],
  [/RPC must connect/, 'The payment network is unavailable right now. Try again shortly.'],
  [/wallet needs more Ethereum mainnet USDC|not enough funds|insufficient funds/i, 'Check that your wallet has enough for the payment and network fee.'],
  [/request a settlement quote|already created|created concurrently/i, 'Refresh to see your latest payment details.'],
  [/checkout belongs to another wallet/i, 'Connect the wallet you used for this payment.']
];

function apiError(path, status, detail) {
  if (status >= 500) return 'ZPay is having trouble loading this right now. Try again shortly.';
  if (status === 401) return path.endsWith('/verify') ? 'Open your wallet and try signing in again.' : 'Connect your wallet to continue.';
  if (status === 404) return path.startsWith('/api/status') ? 'We couldn’t find this payment. Check your wallet and invoice.' : 'We couldn’t find this invoice. Check the link and try again.';
  if (Array.isArray(detail)) return fieldMessages[detail[0]?.loc?.at(-1)] ?? 'Check the information you entered and try again.';
  if (typeof detail === 'string') {
    const minimum = detail.match(/(?:This quote requires at least|minimum amount is)\s+([\d,.]+)\s+([a-z][a-z\d]{0,9})\b/i);
    if (minimum) return `The minimum payment is ${minimum[1]} ${minimum[2]}.`;
    const message = paymentErrors.find(([pattern]) => pattern.test(detail));
    if (message) return message[1];
  }
  if (path.endsWith('/quote')) return 'We couldn’t get a payment amount. Check the amount and wallet addresses, then try again.';
  if (path.endsWith('/transaction')) return 'We couldn’t get this ready for your wallet. Refresh the order and try again.';
  if (path.endsWith('/sync')) return 'We couldn’t refresh this order. Try again in a moment.';
  return 'Something went wrong. Check your details and try again.';
}

async function api(path, method = 'GET', body) {
  const response = await fetch(path, {method, credentials: 'same-origin', headers: body ? {'Content-Type':'application/json'} : {}, body: body ? JSON.stringify(body) : undefined})
    .catch(() => { throw new Error('Check your internet connection and try again.'); });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(apiError(path, response.status, data?.detail));
  return data;
}

let toastTimer;
let observedWallet;
let signingOut = false;
function toast(message, error = false) {
  const element = document.getElementById('toast');
  element.textContent = message; element.className = 'toast' + (error ? ' error' : ''); element.hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => element.hidden = true, error ? 9000 : 6000);
}

function updateWallet() {
  walletLabel.textContent = S.address ? 'Disconnect' : 'Connect wallet';
  walletAddress.hidden = !S.address;
  walletAddress.textContent = S.address ? short(S.address) : '';
  walletButton.setAttribute('aria-label', S.address ? `Disconnect wallet ${short(S.address)}` : 'Connect wallet');
  walletButton.classList.toggle('connected', Boolean(S.address));
}

function walletProvider() {
  const provider = window.ethereum ?? window.phantom?.ethereum;
  if (provider && provider !== observedWallet) {
    observedWallet?.removeListener?.('accountsChanged', walletAccountsChanged);
    provider.on?.('accountsChanged', walletAccountsChanged);
    observedWallet = provider;
  }
  return provider;
}

async function disconnectWallet() {
  if (signingOut) return;
  signingOut = true;
  try {
    await api('/api/auth/logout', 'POST');
    S.address = null;
    S.dashboard = null;
    updateWallet();
    await loadRoute();
  } finally {
    signingOut = false;
  }
}

async function walletAccountsChanged(accounts) {
  const address = accounts?.[0]?.toLowerCase();
  if (!address || !S.address || address === S.address || signingOut) return;
  try {
    await disconnectWallet();
    toast('Wallet changed. Sign in with the active account.');
  } catch (error) {
    toast(error.message, true);
  }
}

async function ensureNetwork(provider) {
  const chain = await walletRequest(provider, 'eth_chainId');
  const target = '0x' + S.config.chain_id.toString(16);
  if (chain.toLowerCase() !== target) {
    await walletRequest(provider, 'wallet_switchEthereumChain', [{chainId: target}], `Switch to ${S.config.chain_name} in your wallet and try again.`);
  }
}

async function walletRequest(provider, method, params, fallback = 'Open your wallet, check the selected account, and try again.') {
  try {
    return await provider.request({method, params});
  } catch (error) {
    if (error?.code === 4001 || /user (rejected|denied|cancel)/i.test(error?.message)) throw new Error('You cancelled the request in your wallet.');
    if (/insufficient funds|gas required/i.test(error?.message)) throw new Error('Check your balance and leave enough ETH to cover the network fee.');
    throw new Error(fallback);
  }
}

async function connect() {
  if (S.address) return disconnectWallet();
  const provider = walletProvider();
  if (!provider) throw new Error('On a phone, open ZPay inside Phantom. On a computer, open it with a wallet like MetaMask.');
  const accounts = await walletRequest(provider, 'eth_requestAccounts');
  const address = accounts[0]?.toLowerCase();
  if (!address) throw new Error('Unlock your wallet and choose an Ethereum account.');
  const challenge = await api('/api/auth/challenge', 'POST', {address});
  const messageHex = '0x' + Array.from(new TextEncoder().encode(challenge.message), byte => byte.toString(16).padStart(2,'0')).join('');
  const signature = await walletRequest(provider, 'personal_sign', [messageHex, address]);
  const verified = await api('/api/auth/verify', 'POST', {nonce:challenge.nonce, signature});
  S.address = verified.address; updateWallet(); toast('Wallet connected.'); await loadRoute();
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
  const provider = walletProvider();
  if (!provider) throw new Error('Open this page inside your wallet to confirm.');
  const availableAccounts = await walletRequest(provider, 'eth_accounts');
  if (!availableAccounts.length) await walletRequest(provider, 'eth_requestAccounts');
  await ensureNetwork(provider);
  const accounts = await walletRequest(provider, 'eth_accounts');
  const sender = tx.from.toLowerCase();
  if (accounts[0]?.toLowerCase() !== sender || S.address !== sender) throw new Error('Select the wallet you used to sign in, then try again.');
  const {chainId, ...request} = tx;
  return walletRequest(provider, 'eth_sendTransaction', [request], 'Your wallet couldn’t complete this request. Check its activity before trying again.');
}

async function waitReceipt(hash) {
  for (let i = 0; i < 120; i++) {
    const receipt = await api('/api/transactions/' + hash);
    if (receipt.confirmed) {
      if (!receipt.success) throw new Error('The request failed in your wallet. Check your balance and refresh the order.');
      return receipt;
    }
    if (i % 5 === 0) toast('Waiting for your payment or change to be confirmed…');
    await sleep(2500);
  }
  throw new Error('This is taking longer than usual. Check your wallet activity before trying again.');
}

async function loadTokens() {
  if (S.tokens.length) return;
  S.tokens = (await api('/api/tokens')).tokens;
}

const orderLabels = {
  FUNDED: 'Money held',
  DELIVERED: 'Ready for review',
  RELEASED: 'Released to seller',
  REFUNDED: 'Refunded',
  DISPUTED: 'In dispute'
};
const paymentLabels = {
  PENDING_DEPOSIT: 'Waiting for payment',
  KNOWN_DEPOSIT_TX: 'Checking payment',
  INCOMPLETE_DEPOSIT: 'Partially paid',
  PROCESSING: 'Payment in progress',
  SUCCESS: 'Payment received',
  REFUNDED: 'Refunded',
  FAILED: 'Payment failed'
};
const paymentNetworks = {
  eth: 'Ethereum Sepolia',
  near: 'NEAR testnet',
  base: 'Base testnet',
  arb: 'Arbitrum testnet',
  bsc: 'BNB Chain testnet',
  aurora: 'Aurora testnet',
  sol: 'Solana testnet'
};
const notificationLabels = {
  'escrow.created': 'Order ready',
  'escrow.funded': 'Buyer paid',
  'escrow.delivered': 'Order delivered',
  'escrow.disputed': 'Dispute opened',
  'escrow.released': 'Money released',
  'escrow.refunded': 'Buyer refunded',
  'payment.succeeded': 'Payment received'
};
const modeLabel = mode => mode === 'escrow' ? 'Buyer protection' : 'Instant payment';
const usdc = amount => (Number(amount || 0) / 1e6).toLocaleString('en-US', {minimumFractionDigits: 2, maximumFractionDigits: 6}) + ' USDC';
const invoiceAmount = amount => S.config.shielded_payouts ? `${money(amount)} USDC` : `$${money(amount)}`;

function orderStatus(link) {
  if (link.state === 'CREATED') return link.onchain ? 'Ready for payment' : 'Draft';
  if (link.state === 'RELEASED' && Number(link.merchant_claim) > 0) return 'Ready to collect';
  return orderLabels[link.state] ?? 'Order in progress';
}

function createButtonText() {
  if (!S.address) return 'Connect wallet to continue';
  return S.mode === 'escrow' ? 'Save draft' : 'Create payment link';
}

function creationForm() {
  const shielded = S.config.shielded_payouts;
  const {deliveryDays, reviewHours} = protectionTimes();
  return `<section class="editor-section" id="create-link" aria-labelledby="create-title">
    <form class="invoice-editor" id="create-form">
      <div class="editor-intro">
        <span class="contours" aria-hidden="true"></span>
        <h2 class="display-heading" id="create-title">Create a<br>payment link</h2>
        <div class="editor-amount">
          <label for="amount">Amount in ${shielded ? 'USDC' : 'USD'}</label>
          <div class="amount-control">
            ${shielded ? '' : '<span aria-hidden="true">$</span>'}
            <input id="amount" name="amount_usd" type="number" inputmode="decimal" min="0.01" max="1000000" step="0.01" value="1.00" required>
          </div>
        </div>
      </div>
      <div class="editor-details">
        <div class="payment-type" role="group" aria-label="Payment type">
          <button type="button" data-mode="escrow" aria-pressed="${S.mode === 'escrow'}">Buyer protection</button>
          <button type="button" data-mode="instant" aria-pressed="${S.mode === 'instant'}">Instant payment</button>
        </div>
        <div class="editor-fields">
          <div class="form-line">
            <label for="title">What’s it for?</label>
            <input id="title" name="title" required minlength="2" maxlength="160" placeholder="Website design">
          </div>
          <div class="form-line">
            <label for="payout">${shielded ? 'Zcash receiving address' : 'NEAR testnet wallet'}<span>Where you’ll get paid</span></label>
            <input id="payout" name="payout_address" placeholder="${shielded ? 'u1… or zs1…' : 'your-name.testnet'}" required maxlength="256" spellcheck="false">
          </div>
          <div id="escrow-fields" ${S.mode !== 'escrow' ? 'hidden' : ''}>
            <div class="editor-times">
              <div class="editor-time">
                <label for="delivery-days">Days to deliver</label>
                <input id="delivery-days" name="delivery_days" type="number" inputmode="numeric" value="${deliveryDays}" min="1" max="90" required>
              </div>
              <div class="editor-time">
                <label for="inspection-hours">Hours to check the work</label>
                <input id="inspection-hours" name="inspection_hours" type="number" inputmode="numeric" value="${reviewHours}" min="1" max="720" required>
              </div>
            </div>
            <div class="form-line">
              <label for="arbiter">Dispute reviewer<span>You can add one later</span></label>
              <input id="arbiter" name="arbiter" placeholder="Reviewer’s wallet address" spellcheck="false">
            </div>
          </div>
          <details class="optional editor-options">
            <summary>Automatic updates for your store</summary>
            <div class="form-line"><label for="webhook">Send updates to</label><input id="webhook" name="webhook_url" type="url" maxlength="512" placeholder="https://your-store.com/payment-updates"></div>
          </details>
        </div>
        <div class="editor-submit">
          <div id="form-error" class="error-text" role="alert"></div>
          <button class="button primary" type="submit" ${S.address ? '' : 'formnovalidate'}><span class="create-button-label">${createButtonText()}</span><span aria-hidden="true">↗</span></button>
        </div>
      </div>
    </form>
  </section>`;
}

function protectionTimes() {
  const defaults = S.config.defaults;
  return {
    deliveryDays: (defaults?.delivery_seconds ?? 604800) / 86400,
    reviewHours: (defaults?.inspection_seconds ?? 172800) / 3600
  };
}

function renderProtection() {
  const {deliveryDays, reviewHours} = protectionTimes();
  return `<section class="protection-section" id="how-it-works" aria-labelledby="protection-title">
    <div class="protection-intro">
      <h2 class="display-heading" id="protection-title">How buyer<br>protection works</h2>
      <p>The buyer pays upfront. Their money is held while you do the work.</p>
    </div>
    <div class="protection-windows">
      <div class="protection-window">
        <p class="window-length">${deliveryDays} <span>days</span></p>
        <h3>To deliver</h3>
        <p>If you miss the agreed deadline, the buyer can get a full refund.</p>
      </div>
      <div class="protection-window review-window">
        <p class="window-length">${reviewHours} <span>hours</span></p>
        <h3>To check the work</h3>
        <p>You can collect after the buyer accepts or the review ends without a dispute.</p>
      </div>
      <p class="protection-defaults">You can change both times when you create a link.</p>
    </div>
  </section>`;
}

function orderRows(links) {
  return `<ul class="order-list">${links.map(link => `
    <li class="order-row">
      <div class="record-amount">${invoiceAmount(link.amount_usd)}</div>
      <div class="order-info">
        <a class="record-link" href="/pay/${encodeURIComponent(link.id)}" data-nav>${escape(link.title)} <span aria-hidden="true">↗</span></a>
        <span class="order-kind">${modeLabel(link.mode)}</span>
      </div>
      <div class="order-status">${link.mode === 'escrow' ? tag(orderStatus(link), link.state) : ''}</div>
      <button class="link-button record-copy" data-copy="${escape(location.origin + '/pay/' + link.id)}">Copy link</button>
    </li>`).join('')}</ul>`;
}

function renderOrders(data) {
  return `<section class="records-section" id="orders" aria-labelledby="orders-title">
    <header class="records-heading">
      <h2 class="display-heading" id="orders-title">Your <span>orders</span></h2>
      ${S.address ? `<div class="records-total"><strong>${invoiceAmount(data.stats.locked_usdc)}</strong><span>Money held</span></div>
        <button class="link-button" data-refresh>Refresh orders <span aria-hidden="true">↻</span></button>` : ''}
    </header>
    <div class="records-content">
      ${data.links.length ? orderRows(data.links) : `<p class="records-empty">${S.address ? 'Orders will appear here after you create a link.' : 'Connect your wallet to see your orders.'}</p>`}
      ${data.participating.length ? `<h3 class="records-subheading">Orders you’re part of</h3>${orderRows(data.participating)}` : ''}
    </div>
  </section>`;
}

function renderPayments(data) {
  const titles = new Map(data.links.map(link => [link.id, link.title]));
  return `<section class="records-section" id="settlements" aria-labelledby="payments-title">
    <header class="records-heading">
      <h2 class="display-heading" id="payments-title">Payment <span>history</span></h2>
      ${S.address ? `<div class="records-total"><strong>${data.stats.settled_count.toLocaleString('en-US')}</strong><span>Payments received</span></div>
        <a href="/api/ledger.csv" class="text-link">Download history <span aria-hidden="true">↓</span></a>` : ''}
    </header>
    <div class="records-content">
      ${data.ledger.length ? `<table class="records-table payment-table" role="table" aria-labelledby="payments-title">
        <thead role="rowgroup"><tr role="row"><th scope="col">Payment</th><th scope="col">Invoice</th><th scope="col">Seller received</th><th scope="col">Status</th></tr></thead>
        <tbody role="rowgroup">${data.ledger.map(receipt => `
          <tr role="row">
            <td class="record-amount" role="cell"><strong>${escape(receipt.amount_in_formatted)}</strong> <small>${escape(receipt.origin_symbol)}</small></td>
            <td class="record-invoice" role="cell"><a class="record-link" href="/pay/${encodeURIComponent(receipt.link_id)}" data-nav>${escape(titles.get(receipt.link_id) || 'Open invoice')} <span aria-hidden="true">↗</span></a>
              ${receipt.updated_at ? `<time datetime="${escape(receipt.updated_at)}">${escape(new Date(receipt.updated_at).toLocaleDateString())}</time>` : ''}</td>
            <td class="record-payout" role="cell">${receipt.status === 'SUCCESS' ? `<span class="mobile-column-label">Seller received</span> ${escape(receipt.amount_out_formatted)} ${assetSymbol(receipt.destination_asset)}` : '—'}</td>
            <td class="record-status" role="cell">${tag(paymentLabels[receipt.status] ?? 'Checking payment', receipt.status)}</td>
          </tr>`).join('')}</tbody>
      </table>` : '<p class="records-empty">Your payments will appear here.</p>'}
    </div>
  </section>`;
}

function renderStoreUpdates(webhooks) {
  if (!webhooks.length) return '';
  return `<section class="records-section" aria-labelledby="updates-title">
    <header class="records-heading">
      <h2 class="display-heading" id="updates-title">Store <span>updates</span></h2>
      <button class="link-button" data-webhook-secret>Show verification key <span aria-hidden="true">↗</span></button>
    </header>
    <div class="records-content">
      <table class="records-table updates-table" aria-labelledby="updates-title">
        <thead><tr><th scope="col">Attempts</th><th scope="col">Update</th><th scope="col">Status</th></tr></thead>
        <tbody>${webhooks.map(row => `<tr><td class="record-amount">${row.attempts}</td><td>${notificationLabels[row.event] ?? 'Payment update'}</td><td>${row.delivered ? 'Sent' : row.attempts >= 8 ? 'Couldn’t send' : 'Waiting to retry'}</td></tr>`).join('')}</tbody>
      </table>
    </div>
  </section>`;
}

function renderDashboard() {
  const data = S.dashboard || {links: [], participating: [], ledger: [], webhooks: [], stats: {links: 0, locked_usdc: '0', settled_count: 0}};
  app.innerHTML = `
    <section class="showcase" aria-labelledby="home-title">
      <div class="showcase-top">
        <span class="mode-label">${S.config.shielded_payouts ? 'Live payments' : 'Test payments only'}</span>
        <a class="text-link" href="/#how-it-works" data-nav>How it works <span aria-hidden="true">↗</span></a>
      </div>
      <div class="hero-art" aria-hidden="true">
        <div class="orbits"></div><div class="orbit-light"></div><div class="dot-field"></div>
        <div class="chrome-object"><span class="chrome-ring chrome-ring-back"></span><span class="chrome-ring chrome-ring-front"></span><span class="chrome-ring chrome-ring-loop"></span></div>
      </div>
      <div class="hero-content">
        <h1 id="home-title"><span>Protected</span> <span>payments</span></h1>
        <p>Share a payment link and give your buyer time to check the work before you get paid.</p>
        <a class="button hero-cta" href="/#create-link" data-nav>Create a payment link <span aria-hidden="true">↗</span></a>
      </div>
    </section>
    <div class="section-divider" aria-hidden="true"></div>
    ${creationForm()}
    ${renderProtection()}
    ${renderOrders(data)}
    ${renderPayments(data)}
    ${renderStoreUpdates(data.webhooks)}
    ${!S.config.escrow_configured ? `<section class="setup"><details><summary>Set up buyer protection for this site</summary>
      <p>This step is for whoever manages this ZPay site. It only needs to be done once.</p>
      <button class="button secondary small" data-deploy>Set up buyer protection</button>
      <div id="deployment-result"></div>
    </details></section>` : ''}`;
}

function invoiceSummary(link) {
  const payout = link.payout_address ? escape(link.payout_address) : 'Private Zcash address';
  return `<aside class="invoice">
    <div class="invoice-intro">
      <span class="contours" aria-hidden="true"></span>
      <span class="invoice-kind">${modeLabel(link.mode)}</span>
      <h1>${escape(link.title)}</h1>
      <div class="invoice-amount">${invoiceAmount(link.amount_usd)}</div>
    </div>
    <dl class="invoice-meta">
      <div><dt>Seller’s sign-in wallet</dt><dd class="mono">${escape(short(link.merchant))}</dd></div>
      <div><dt>Receiving address</dt><dd>${payout}</dd></div>
      ${link.mode === 'escrow' ? `
        <div><dt>Time to deliver</dt><dd>${duration(link.delivery_seconds)} after payment</dd></div>
        <div><dt>Time to check the work</dt><dd>${duration(link.inspection_seconds)} after delivery</dd></div>
        ${link.buyer ? `<div><dt>Buyer’s wallet</dt><dd class="mono">${escape(short(link.buyer))}</dd></div>` : ''}
        <div><dt>Dispute reviewer</dt><dd class="mono">${escape(short(link.arbiter))}</dd></div>` : ''}
      ${S.config.fee_bps ? `<div><dt>ZPay fee</dt><dd>${S.config.fee_bps / 100}% when the seller is paid</dd></div>` : ''}
    </dl>
    ${S.config.shielded_payouts ? '<p class="hint">Public payment records can show the receiving address and amount.</p>' : ''}
  </aside>`;
}

function duration(seconds) {
  const unit = seconds % 86400 === 0 ? 'day' : 'hour';
  const value = seconds / (unit === 'day' ? 86400 : 3600);
  return new Intl.NumberFormat('en-US', {style: 'unit', unit, unitDisplay: 'long', maximumFractionDigits: 2}).format(value);
}

const stateDescriptions = {
  FUNDED: 'The money is held. The seller can now start the work.',
  DELIVERED: 'The buyer can accept the work or raise a dispute before the review ends.',
  RELEASED: 'The money has been released for the seller to receive.',
  REFUNDED: 'Any money paid for this order has been returned to the buyer’s wallet.',
  DISPUTED: 'The money stays held until two of the buyer, seller, and reviewer agree on how to split it.'
};
const actionNames = {
  create: 'Get invoice ready',
  fund: 'Pay with buyer protection',
  deliver: 'Mark as delivered',
  approve: 'Accept work and pay',
  release: 'Release payment',
  refund: 'Return money to buyer',
  cancel: 'Cancel order',
  dispute: 'Open dispute',
  vote: 'Vote on refund',
  settle: 'Collect payment',
  claim: 'Send USDC to my wallet'
};

function orderDescription(link) {
  if (link.state === 'CREATED') {
    if (!S.config.escrow_configured) return 'Buyer protection is being set up. Your invoice is saved as a draft.';
    if (link.onchain) return S.address === link.merchant ? 'Share the link with your buyer so they can pay.' : 'Your money will be held while the seller does the work.';
    if (S.address !== link.merchant) return 'You can pay once the seller finishes setting up this invoice.';
    return link.arbiter ? 'Get this invoice ready so the buyer can pay.' : 'Add a dispute reviewer to get this invoice ready.';
  }
  if (link.state === 'RELEASED' && Number(link.merchant_claim) > 0) return 'The seller can now collect their payment.';
  return stateDescriptions[link.state] ?? 'Refresh to see the latest update.';
}

function escrowPanel(link) {
  const states = ['CREATED', 'FUNDED', 'DELIVERED', 'RELEASED'];
  const steps = ['Set up', 'Money held', 'Review', 'Released'];
  const progress = link.state === 'DISPUTED' ? 2 : states.indexOf(link.state);
  const actions = link.actions ?? [];
  const merchant = S.address === link.merchant;
  const canEditReviewer = merchant && link.state === 'CREATED' && !link.onchain;
  const hasClaim = Number(link.merchant_claim) > 0;
  const hasRefund = Number(link.buyer_refund) > 0;
  const actionButtons = actions.filter(action => action !== 'evidence').map(action =>
    `<button class="button ${action === 'cancel' ? 'danger' : action === 'dispute' ? 'secondary' : 'primary'}" data-action="${action}" ${!S.config.escrow_configured || (action === 'create' && !link.arbiter) ? 'disabled' : ''}>${actionNames[action]}</button>`
  ).join('');
  return `<section class="panel checkout-panel">
    <header class="checkout-status"><h2>Order status</h2>${tag(orderStatus(link), link.state)}</header>
    ${progress >= 0 ? `<ol class="timeline" aria-label="Order progress">${steps.map((step, index) => `<li class="${index <= progress ? 'done' : ''}" ${index === progress ? 'aria-current="step"' : ''}><span class="step-dot" aria-hidden="true"></span>${step}</li>`).join('')}</ol>` : ''}
    <p class="muted">${orderDescription(link)}</p>
    ${link.delivery_deadline ? `<div class="receipt-row"><span>Deliver by</span><span>${date(link.delivery_deadline)}</span></div>` : ''}
    ${link.inspection_deadline ? `<div class="receipt-row"><span>Review ends</span><span>${date(link.inspection_deadline)}</span></div>` : ''}
    ${hasClaim || hasRefund ? `<dl class="order-outcome">
      ${hasClaim ? `<div><dt>Seller can collect</dt><dd>${usdc(link.merchant_claim)}</dd></div>` : ''}
      ${hasRefund ? `<div><dt>Returned to buyer</dt><dd>${usdc(link.buyer_refund)}</dd></div>` : ''}
    </dl>` : ''}
    <div class="actions">
      ${S.address ? actionButtons : '<button class="button primary" data-connect>Connect wallet to continue</button>'}
      ${canEditReviewer ? `<button class="button secondary" data-arbiter>${link.arbiter ? 'Change reviewer' : 'Add reviewer'}</button>` : ''}
      ${merchant && link.state === 'CREATED' && link.onchain ? `<button class="button secondary" data-copy="${escape(location.origin + '/pay/' + link.id)}">Copy payment link</button>` : ''}
      ${S.config.shielded_payouts && link.state === 'RELEASED' && merchant && (!S.checkout || canRequote(S.checkout)) ? '<button class="button secondary" data-quote-zec>Check Zcash payout</button>' : ''}
    </div>
    ${S.config.escrow_configured && S.address ? '<button class="link-button" data-sync>Refresh status</button>' : ''}
    <div id="evidence-list"></div>
    ${actions.includes('evidence') ? `<form id="evidence-form">
      <div class="field"><label for="evidence-content">Details to share</label><textarea id="evidence-content" name="content" minlength="3" maxlength="4000" required placeholder="Describe what happened or share a link to the work."></textarea></div>
      <button class="button secondary" type="submit">Share details</button>
    </form>` : ''}
    ${S.checkout ? (S.config.shielded_payouts ? mayaReceipt(S.checkout) : swapReceipt(S.checkout)) : ''}
  </section>`;
}

function instantPanel() {
  if (S.config.shielded_payouts) return `<section class="panel checkout-panel"><h2 class="display-heading">Pay this invoice</h2>
    ${S.checkout ? mayaReceipt(S.checkout) : '<p class="muted">Use USDC on Ethereum. The seller will receive Zcash.</p>'}
    ${!S.checkout || canRequote(S.checkout) ? `<div class="actions"><button class="button primary" data-quote-zec>${S.address ? 'See payment amount' : 'Connect wallet to continue'}</button></div>` : ''}
  </section>`;
  if (S.checkout) return `<section class="panel checkout-panel"><h2 class="display-heading">Payment details</h2>${swapReceipt(S.checkout)}
    ${S.checkout.status === 'PENDING_DEPOSIT' || terminalSwapStates.includes(S.checkout.status) ? '<div class="actions"><button class="button secondary" data-new-quote>Start a new payment</button></div>' : ''}
  </section>`;
  const tokens = S.tokens.filter(token => Object.hasOwn(paymentNetworks, token.blockchain));
  return `<section class="panel checkout-panel"><h2 class="display-heading">Pay this invoice</h2>
    <p class="muted">Choose what to pay with to see the exact amount and when to send it.</p>
    ${!tokens.length ? '<div class="notice">Payment options are temporarily unavailable.</div><button class="button secondary" data-refresh>Try again</button>' : `
      <form id="quote-form" class="invoice-meta">
        <div class="form-line"><label for="token">Pay with</label><select id="token" name="origin_asset">${tokens.map(token => `<option value="${escape(token.assetId)}" ${token.blockchain === 'eth' && token.symbol === 'USDC' ? 'selected' : ''}>${escape(token.symbol)} · ${paymentNetworks[token.blockchain]}</option>`).join('')}</select></div>
        <div class="form-line"><label for="refund">Wallet for refunds<span>Use the same network as your payment</span></label><input id="refund" name="refund_address" value="${escape(S.address || '')}" required></div>
        <div class="actions"><button class="button primary" type="submit" ${S.address ? '' : 'formnovalidate'}>${S.address ? 'See payment amount' : 'Connect wallet to continue'}</button></div>
      </form>`}
  </section>`;
}

function canRequote(session) {
  return ['FAILED', 'REFUNDED'].includes(session.status) ||
    session.status === 'PENDING_DEPOSIT' && new Date(session.deadline).getTime() <= Date.now();
}

function paymentReferenceForm() {
  return `<details class="optional payment-reference" id="payment-lookup"><summary>Already sent the payment?</summary>
    <form id="tx-form"><div class="field"><label for="tx-hash">Payment reference from your wallet</label><input id="tx-hash" name="tx_hash" class="mono" required placeholder="0x…"><p class="hint">Open the payment in your wallet and copy its reference.</p></div>
    <button class="button secondary small" type="submit">Find my payment</button></form>
  </details>`;
}

function mayaReceipt(session) {
  const details = session.upstream_status;
  const pending = session.status === 'PENDING_DEPOSIT';
  const live = pending && new Date(session.deadline).getTime() > Date.now() + 60000;
  const amount = session.status === 'REFUNDED' ? details.settled_amount : session.amount_out_formatted;
  const claiming = session.purpose === 'escrow' && Number(S.link.merchant_claim) > 0;
  const action = claiming ? 'Send USDC to my wallet' : session.purpose === 'escrow' ? 'Send my Zcash payout' : 'Pay from wallet';
  return `<div class="invoice-meta">
    <div>${tag(paymentLabels[session.status] ?? 'Checking payment', session.status)}</div>
    <div class="receipt-row"><span>Payment amount</span><span>${escape(session.amount_in_formatted)} USDC</span></div>
    ${session.status === 'FAILED' ? '' : `<div class="receipt-row"><span>${session.status === 'REFUNDED' ? 'Money returned' : session.status === 'SUCCESS' ? 'Seller received' : 'Seller gets about'}</span><span>${escape(amount)} ${session.status === 'REFUNDED' ? 'USDC' : 'ZEC'}</span></div>`}
    ${pending ? `
      <div class="receipt-row"><span>Minimum payout</span><span>${escape(details.minimum_output)} ZEC</span></div>
      <div class="receipt-row"><span>Conversion fee</span><span>${escape(details.liquidity_fee)} ZEC</span></div>
      <div class="receipt-row"><span>Zcash transfer fee</span><span>${escape(details.outbound_fee)} ZEC</span></div>
      <div class="receipt-row"><span>Pay by</span><span>${escape(new Date(session.deadline).toLocaleString())}</span></div>` : ''}
    ${live ? `<div class="actions"><button class="button primary" data-send-maya>${action}</button></div><p class="hint">Your wallet shows the network fees before you pay.</p>` : ''}
    ${pending || session.status === 'KNOWN_DEPOSIT_TX' ? paymentReferenceForm() : ''}
    ${details.destination_tx ? `<div class="receipt-row"><span>Payout reference</span><button class="link-button" data-copy="${escape(details.destination_tx)}" aria-label="Copy payout reference">${escape(short(details.destination_tx))}</button></div>` : ''}
  </div>`;
}

function shortfallMessage(session) {
  const required = session.upstream_status?.quoteResponse?.quote?.minAmountIn;
  const paid = session.upstream_status?.swapDetails?.depositedAmount;
  if (!/^\d+$/.test(required) || !/^\d+$/.test(paid) || BigInt(required) <= BigInt(paid)) return '';
  const places = session.purpose === 'escrow' ? 6 : S.tokens.find(token => token.assetId === session.origin_asset)?.decimals;
  if (!Number.isInteger(places)) return 'Your payment was short. Send the rest to the same address before the deadline.';
  const digits = (BigInt(required) - BigInt(paid)).toString().padStart(places + 1, '0');
  const amount = places > 0 ? `${digits.slice(0, -places)}.${digits.slice(-places)}`.replace(/\.?0+$/, '') : digits;
  return `Send ${amount} more ${session.origin_symbol} to the same address before the deadline.`;
}

function swapReceipt(session) {
  const success = session.status === 'SUCCESS';
  const terminal = terminalSwapStates.includes(session.status);
  const deadline = new Date(session.deadline);
  const beforeDeadline = deadline > new Date();
  const shortfall = beforeDeadline ? shortfallMessage(session) : '';
  const awaitingPayment = session.purpose === 'instant' && session.status === 'PENDING_DEPOSIT';
  const canPay = awaitingPayment && beforeDeadline && session.origin_blockchain === 'eth';
  const showPaymentAddress = beforeDeadline && (awaitingPayment || session.status === 'INCOMPLETE_DEPOSIT');
  const refundNote = session.status === 'REFUNDED' ? 'Check the wallet you chose for refunds.' : 'Check your wallet for a payment or refund before trying again.';
  return `<div class="invoice-meta">
    <div>${tag(paymentLabels[session.status] ?? 'Checking payment', session.status)}</div>
    <div class="receipt-row"><span>Payment amount</span><span>${escape(session.amount_in_formatted)} ${escape(session.origin_symbol)}</span></div>
    ${!terminal || success ? `<div class="receipt-row"><span>${success ? 'Seller received' : 'Seller gets about'}</span><span>${escape(session.amount_out_formatted)} ${assetSymbol(session.destination_asset)}</span></div>` : ''}
    ${terminal ? (success ? '' : `<p class="hint">${refundNote}</p>`) : `
      <div class="receipt-row"><span>Pay by</span><span>${escape(deadline.toLocaleString())}</span></div>
      ${shortfall ? `<div class="notice error">${escape(shortfall)}</div>` : ''}
      ${canPay ? '<div class="actions"><button class="button primary" data-send-instant>Pay from wallet</button></div>' : ''}
      ${showPaymentAddress ? `<details class="optional payment-reference" id="other-wallet-payment" ${canPay ? '' : 'open'}><summary>Pay from another wallet</summary>
        <div class="deposit-qr"><img src="/api/status/${encodeURIComponent(session.deposit_address)}/qr.svg" alt="Scan this code to get the payment address" width="174" height="174"></div>
        <div class="copybox">${escape(session.deposit_address)}</div>
        <button class="link-button" data-copy="${escape(session.deposit_address)}">Copy payment address</button>
      </details>` : ''}
      ${paymentReferenceForm()}`}
  </div>`;
}


async function renderCheckout() {
  const link = S.link;
  const layout = document.createElement('div');
  layout.className = 'checkout-layout';
  if (S.checkout) layout.dataset.payment = S.checkout.deposit_address;
  layout.innerHTML = invoiceSummary(link);
  const renderPanel = link.mode === 'escrow' ? escrowPanel : instantPanel;
  let panel;
  try {
    panel = renderPanel(link);
  } catch (error) {
    console.error(error);
    panel = '<section class="panel"><h2>We couldn’t load the payment details</h2><div class="actions"><button class="button secondary" data-refresh>Try again</button></div></section>';
  }
  layout.insertAdjacentHTML('beforeend', panel);
  const previous = app.querySelector('.checkout-layout');
  if (S.checkout && previous?.dataset.payment === layout.dataset.payment) {
    for (const details of layout.querySelectorAll('.payment-reference')) {
      const oldDetails = previous.querySelector('#' + details.id);
      if (oldDetails) details.open = oldDetails.open;
    }
  }
  app.innerHTML = `<div class="checkout-top"><a class="checkout-back" href="/" data-nav><span aria-hidden="true">←</span> Back to dashboard</a>
    ${S.config.shielded_payouts ? '' : '<span class="mode-label">Test payments only</span>'}</div>`;
  app.append(layout);
  if (S.address && [link.merchant,link.buyer,link.arbiter].includes(S.address) && link.mode === 'escrow') {
    const target = document.getElementById('evidence-list');
    const data = await api(`/api/links/${link.id}/evidence`).catch(()=>({evidence:[]}));
    if (target) target.innerHTML = data.evidence.map(entry => `<article class="evidence-entry">
      <div class="row between"><span class="tag">${entry.kind === 'delivery' ? 'Delivery notes' : 'Dispute details'}</span><span class="hint mono">${escape(short(entry.author))}</span></div>
      <p>${escape(entry.content)}</p>
    </article>`).join('');
  }
}

function showRouteError(error) {
  app.innerHTML = `<div class="loading"><h2>We couldn’t open this page</h2><p>${escape(error.message)}</p><button class="button secondary" data-refresh>Try again</button></div>`;
}

function writeCheckoutStorage(key, value) {
  try {
    if (value === null) localStorage.removeItem(key);
    else localStorage.setItem(key, value);
  } catch {
    // Keep the current checkout usable if the wallet browser blocks storage.
  }
}

function readCheckoutStorage(key) {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

async function restoreCheckout(id, address) {
  if (!address) return null;
  const saved = readCheckoutStorage(`zpay:${address}:${id}`);
  let session = saved ? (await api('/api/status/' + encodeURIComponent(saved)).catch(()=>({session:null}))).session : null;
  if (!S.config.shielded_payouts) return session;
  if (!session) session = (await api(`/api/links/${encodeURIComponent(id)}/checkout`)).session;
  if (session) {
    const pendingHash = readCheckoutStorage(`zpay:tx:${session.deposit_address}`);
    if (pendingHash) {
      const result = await api(`/api/status/${encodeURIComponent(session.deposit_address)}/submit`, 'POST', {tx_hash:pendingHash}).catch(()=>null);
      if (result) session = result.session;
    }
  }
  return session;
}

async function loadRoute() {
  const path = location.pathname;
  const address = S.address;
  const isCurrent = () => path === location.pathname && address === S.address;
  S.link = null;
  S.checkout = null;
  try {
    const match = path.match(/^\/pay\/([^/]+)\/?$/);
    if (!match) {
      const dashboard = address ? await api('/api/links') : null;
      if (!isCurrent()) return;
      S.dashboard = dashboard;
      renderDashboard();
      if (location.hash) document.getElementById(location.hash.slice(1))?.scrollIntoView();
      return;
    }
    app.innerHTML = '<div class="loading">Loading invoice…</div>';
    const id = decodeURIComponent(match[1]);
    const {link} = await api('/api/links/' + encodeURIComponent(id));
    if (!isCurrent()) return;
    S.link = link;
    if (link.mode === 'escrow') renderCheckout().catch(error => {if (isCurrent()) showRouteError(error);});
    else if (!S.config.shielded_payouts) await loadTokens().catch(error=>toast(error.message,true));
    if (!isCurrent()) return;
    const checkout = await restoreCheckout(id, address).catch(error => {
      if (isCurrent()) toast(error.message, true);
      return null;
    });
    if (!isCurrent() || S.checkout) return;
    S.checkout = checkout;
    if (link.mode !== 'escrow' || checkout) await renderCheckout();
  } catch (error) {
    if (isCurrent()) showRouteError(error);
  }
}

async function saveCheckout(session) {
  S.checkout = session;
  writeCheckoutStorage(`zpay:${S.address}:${S.link.id}`, session.deposit_address);
  await renderCheckout();
}

async function runAction(action) {
  requireWallet(); const link = S.link;
  const explanation = {
    create: 'Confirm to make this invoice ready for the buyer to pay.',
    fund: 'Your payment is held while the seller does the work. Your wallet may ask you to approve the amount first, then confirm the payment.',
    approve: 'Accept the work and let the seller collect the held payment.',
    release: 'The time to check the work has ended. Confirm so the seller can collect.',
    refund: 'The delivery deadline passed. Send the full payment back to the buyer’s wallet.',
    cancel: 'Close this order. Any money already paid goes back to the buyer’s wallet.',
    dispute: 'Hold the payment while you discuss the issue. Two people must agree on how to divide the money.',
    deliver: 'Share what you delivered. The buyer’s time to check the work starts after you confirm.',
    vote: 'Enter the percentage to return to the buyer. The buyer and seller can agree directly, or either can agree with the reviewer. The money moves once two people choose the same percentage.',
    settle: 'See how much you’ll receive at the address on this invoice.',
    claim: 'Send the money to your Ethereum wallet. From there you can send it to your Zcash address.'
  };
  const extra = action === 'deliver' ? '<div class="field"><label for="proof">Delivery details</label><textarea id="proof" name="proof" minlength="3" maxlength="4000" required placeholder="Tracking number, a link to the work, or a short note"></textarea></div>'
    : action === 'vote' ? '<div class="field"><label for="buyer-percent">Return to the buyer (%)</label><input id="buyer-percent" name="buyer_percent" type="number" min="0" max="100" step="0.01" placeholder="40" required></div>' : '';
  const amount = ['settle', 'claim'].includes(action) ? usdc(link.merchant_claim) : `${link.amount_usd} USDC`;
  const confirmed = await ask(actionNames[action], `<p>${escape(explanation[action])}</p>${extra}<p><strong>${escape(amount)}</strong> · Your wallet shows the network fee before you confirm.</p>`,
    action === 'settle' ? 'See payout amount' : 'Continue in wallet');
  if (!confirmed) return;
  const body = {action, proof:confirmed.proof || '', buyer_bps:Math.round(Number(confirmed.buyer_percent || '0') * 100)};
  let quote;
  if (action === 'settle') {
    await loadTokens();
    const token = S.tokens.find(t=>t.blockchain === 'eth' && t.contractAddress?.toLowerCase() === S.config.token_address.toLowerCase());
    if (!token) throw new Error('This payout option is temporarily unavailable. Try again shortly.');
    quote = (await api(`/api/links/${link.id}/quote`,'POST',{origin_asset:token.assetId,refund_address:S.address})).session;
    body.deposit_address = quote.deposit_address;
    const accepted = await ask('Check your payout', `
      <div class="receipt-row"><span>You send</span><span>${escape(quote.amount_in_formatted)} USDC</span></div>
      <div class="receipt-row"><span>You receive about</span><span>${escape(quote.amount_out_formatted)} test ${assetSymbol(quote.destination_asset)}</span></div>
      <div class="receipt-row"><span>Receiving address</span><span>${escape(link.payout_address)}</span></div>
      <p>The amount you receive includes conversion fees. If the payout fails, your money goes back to your Ethereum wallet.</p>`);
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
  await renderCheckout(); toast('Confirmed. Your order is up to date.');
}

document.addEventListener('click', async event => {
  const button = event.target.closest('button,a'); if (!button) return;
  if (S.config && button.matches('[data-nav]')) {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    const target = new URL(button.href);
    const section = target.pathname === location.pathname && document.getElementById(target.hash.slice(1));
    history.pushState({}, '', target.pathname + target.hash);
    if (section) section.scrollIntoView();
    else await loadRoute();
    return;
  }
  if (button.dataset.mode) {
    S.mode = button.dataset.mode;
    document.querySelectorAll('[data-mode]').forEach(item => item.setAttribute('aria-pressed', String(item.dataset.mode === S.mode)));
    document.getElementById('escrow-fields').hidden = S.mode !== 'escrow';
    document.querySelector('.create-button-label').textContent = createButtonText();
    return;
  }
  if (button.dataset.copy) {
    try {
      await navigator.clipboard.writeText(button.dataset.copy);
      toast('Copied.');
    } catch {
      toast('Couldn’t copy. Select the text and copy it directly.', true);
    }
    return;
  }
  if (S.busy || signingOut || (!S.config && !button.hasAttribute('data-refresh'))) return;
  S.busy = true; button.disabled = true;
  try {
    if (button === walletButton || button.hasAttribute('data-connect')) await connect();
    else if (button.hasAttribute('data-refresh')) {
      if (S.config) await loadRoute();
      else await init().catch(showRouteError);
    } else if (button.hasAttribute('data-sync')) {S.link = (await api(`/api/links/${S.link.id}/sync`,'POST')).link; await renderCheckout();}
    else if (button.dataset.action) await runAction(button.dataset.action);
    else if (button.hasAttribute('data-arbiter')) {
      const value = await ask('Choose a dispute reviewer',
        '<p>The buyer, seller, and reviewer each use their own wallet.</p><div class="field"><label for="arbiter-address">Reviewer’s Ethereum wallet address</label><input id="arbiter-address" name="address" required placeholder="0x…"></div>',
        'Save reviewer');
      if (value) {S.link = (await api(`/api/links/${S.link.id}/arbiter`,'PATCH',value)).link; await renderCheckout();}
    } else if (button.hasAttribute('data-new-quote')) {
      writeCheckoutStorage(`zpay:${S.address}:${S.link.id}`, null); S.checkout = null; await renderCheckout();
    } else if (button.hasAttribute('data-quote-zec')) {
      if (!S.address) {
        await connect();
        if (!S.address || (S.checkout && !canRequote(S.checkout))) return;
      }
      await loadTokens();
      const {session} = await api(`/api/links/${S.link.id}/quote`, 'POST', {origin_asset:S.tokens[0].assetId, refund_address:S.address});
      await saveCheckout(session);
    } else if (button.hasAttribute('data-send-maya')) {
      requireWallet();
      const session = S.checkout;
      if (session.purpose === 'escrow' && BigInt(S.link.merchant_claim) > 0n) {
        await runAction('claim');
        return;
      }
      const path = `/api/status/${encodeURIComponent(session.deposit_address)}`;
      const pendingKey = `zpay:tx:${session.deposit_address}`;
      const pendingHash = readCheckoutStorage(pendingKey);
      if (pendingHash) {
        const tracked = await api(path + '/submit', 'POST', {tx_hash:pendingHash});
        await saveCheckout(tracked.session);
        return;
      }
      const accepted = await ask('Confirm payment', `
        <div class="receipt-row"><span>You send</span><span>${escape(session.amount_in_formatted)} USDC</span></div>
        <div class="receipt-row"><span>Minimum Zcash payout</span><span>${escape(session.upstream_status.minimum_output)} ZEC</span></div>
        <p>Your wallet shows the fee before you confirm. If the payment fails, the money goes back to the wallet it came from.</p>`);
      if (!accepted) return;
      let prepared = await api(path + '/transaction', 'POST');
      if (prepared.approval) {
        await waitReceipt(await sendTransaction(prepared.approval));
        prepared = await api(path + '/transaction', 'POST');
        if (prepared.approval) throw new Error('Your approval is still being checked. Try again shortly.');
      }
      const hash = await sendTransaction(prepared.transaction);
      writeCheckoutStorage(pendingKey, hash);
      const tracked = await api(path + '/submit', 'POST', {tx_hash:hash});
      await saveCheckout(tracked.session);
    } else if (button.hasAttribute('data-send-instant')) {
      const confirmation = await ask('Confirm instant payment',
        `<p>Pay <strong>${escape(S.checkout.amount_in_formatted)} ${escape(S.checkout.origin_symbol)}</strong>. The seller is paid as soon as this goes through. Your wallet will show the network fee.</p>`);
      if (confirmation) {
        const prepared = await api(`/api/status/${encodeURIComponent(S.checkout.deposit_address)}/transaction`,'POST');
        const hash = await sendTransaction(prepared.transaction); await waitReceipt(hash);
        const data = await api(`/api/status/${encodeURIComponent(S.checkout.deposit_address)}/submit`,'POST',{tx_hash:hash}); await saveCheckout(data.session);
      }
    } else if (button.hasAttribute('data-deploy')) {
      requireWallet();
      const confirmed = await ask('Set up buyer protection',
        `<p>Set up this ZPay site to hold payments on ${escape(S.config.chain_name)}. Your wallet will show the fee before you confirm.</p>`);
      if (confirmed) {
        const prepared = await api('/api/escrow/deployment','POST');
        const receipt = await waitReceipt(await sendTransaction(prepared.transaction));
        const target = document.getElementById('deployment-result');
        if (target) {
          const address = escape(receipt.contract_address);
          target.innerHTML = `<p>Send this address to whoever manages this ZPay site so they can finish setup.</p><div class="copybox">${address}</div><button class="link-button" data-copy="${address}">Copy setup address</button>`;
        }
        toast('Setup confirmed in your wallet.');
      }
    } else if (button.hasAttribute('data-webhook-secret')) {
      const data = await api('/api/account/webhook-secret');
      await ask('Store verification key',`<p>Your store uses this key to verify payment updates from ZPay. Keep it private.</p><div class="copybox">${escape(data.secret)}</div>`,'Close');
    }
  } catch (error) {toast(error.message || 'Something went wrong. Try again shortly.',true);}
  finally {S.busy = false; button.disabled = false;}
});

document.addEventListener('submit', async event => {
  const form = event.target;
  if (!['create-form','quote-form','evidence-form','tx-form'].includes(form.id)) return;
  event.preventDefault(); if (S.busy) return;
  S.busy = true; const submit = form.querySelector('button[type="submit"],button'); submit.disabled = true;
  try {
    const data = Object.fromEntries(new FormData(form));
    if (!S.address) {
      await connect();
      const newForm = document.getElementById(form.id);
      if (newForm) {
        for (const [key, value] of Object.entries(data)) {
          if (key === 'refund_address' && !value) continue;
          newForm.elements[key].value = value;
        }
      }
      return;
    }
    if (form.id === 'create-form') {
      const payload = {title:data.title, amount_usd:data.amount_usd, payout_address:data.payout_address.trim(), mode:S.mode, arbiter:data.arbiter.trim() || null, webhook_url:data.webhook_url.trim() || null};
      if (S.mode === 'escrow') {
        payload.delivery_seconds = Number(data.delivery_days) * 86400;
        payload.inspection_seconds = Number(data.inspection_hours) * 3600;
      }
      const created = await api('/api/links','POST',payload);
      await loadRoute();
      const confirmation = await ask(S.mode === 'escrow' ? 'Draft saved' : 'Payment link created',
        `<p>${S.mode === 'escrow' ? 'Open the invoice to get it ready for the buyer to pay.' : 'Share this link with your buyer.'}</p><div class="copybox">${escape(location.origin + created.pay_url)}</div>`,
        'Open invoice');
      if (confirmation) {history.pushState({},'',created.pay_url); await loadRoute();}
    } else if (form.id === 'quote-form') {
      const quoted = await api(`/api/links/${S.link.id}/quote`,'POST',data); await saveCheckout(quoted.session);
    } else if (form.id === 'evidence-form') {
      await api(`/api/links/${S.link.id}/evidence`,'POST',{kind:'dispute',content:data.content}); await renderCheckout(); toast('Details shared.');
    } else if (form.id === 'tx-form') {
      const checkoutId = S.checkout.deposit_address;
      const updated = await api(`/api/status/${encodeURIComponent(checkoutId)}/submit`,'POST',data);
      if (S.config.shielded_payouts) writeCheckoutStorage(`zpay:tx:${checkoutId}`, data.tx_hash);
      await saveCheckout(updated.session);
    }
  } catch (error) {
    const target = document.getElementById('form-error'); if (form.id === 'create-form' && target) target.textContent = error.message;
    toast(error.message,true);
  } finally {S.busy = false; submit.disabled = false;}
});

window.addEventListener('popstate',()=>{if (S.config) loadRoute();});

async function init() {
  const [config, auth] = await Promise.all([api('/api/config'), api('/api/auth/me')]);
  S.config = config; S.address = auth.address;
  const testFunds = document.getElementById('test-funds');
  testFunds.hidden = !config.faucet_url;
  if (config.faucet_url) testFunds.href = config.faucet_url;
  updateWallet();
  const provider = walletProvider();
  const address = S.address;
  if (address && provider) {
    provider.request({method:'eth_accounts'}).then(accounts => {
      if (S.address === address && provider === observedWallet) return walletAccountsChanged(accounts);
    }).catch(()=>{});
  }
  await loadRoute();
}

setInterval(async()=>{
  const link = S.link;
  const checkout = S.checkout;
  if (S.busy || signingOut || !link || !S.address || ['INPUT','TEXTAREA','SELECT'].includes(document.activeElement.tagName) || dialog.open) return;
  try {
    const [order, receipt] = await Promise.all([
      S.config.escrow_configured && link.mode === 'escrow' ? api(`/api/links/${link.id}/sync`,'POST') : null,
      checkout && !terminalSwapStates.includes(checkout.status) ? api('/api/status/' + encodeURIComponent(checkout.deposit_address)) : null
    ]);
    if (S.busy || signingOut || link !== S.link || checkout !== S.checkout || !(order || receipt)) return;
    if (order) S.link = order.link;
    if (receipt) S.checkout = receipt.session;
    await renderCheckout();
  } catch (error) {
    if (link === S.link) toast(error.message,true);
  }
},15000);

init().catch(showRouteError);

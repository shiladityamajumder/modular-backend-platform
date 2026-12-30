// A small client for the API, without a framework or a build step.
// Everything from the server is inserted as text, never as HTML.

const API = '/api/v1';
const main = document.getElementById('main');
const nav = document.getElementById('nav');
const notice = document.getElementById('notice');
let seller = null;
let timer = null;
let latestRoute = 0;

// --- Helpers ----------------------------------------------------------------
function h(tag, attributes = {}, ...children) {
  const [name, ...classes] = tag.split('.');
  const node = document.createElement(name);
  if (classes.length) node.className = classes.join(' ');
  for (const [key, value] of Object.entries(attributes)) {
    if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
    else if (key in node) node[key] = value;
    else node.setAttribute(key, value);
  }
  node.append(...children.flat().filter((child) => child !== null && child !== undefined && child !== false));
  return node;
}

async function api(method, path, body, headers = {}) {
  const response = await fetch(API + path, {
    method,
    headers: body ? { 'Content-Type': 'application/json', ...headers } : headers,
    body: body && JSON.stringify(body),
  });
  const text = await response.text();
  if (response.ok) return text ? JSON.parse(text) : null;
  let problem = { detail: 'The server did not answer.' };
  try { problem = JSON.parse(text); } catch { /* not from the API */ }
  if (problem.code === 'not_logged_in') seller = null;
  const fields = (problem.errors ?? []).map((error) => `${error.field}: ${error.message}`);
  throw Object.assign(new Error([problem.detail, ...fields].join(' ')), { status: response.status });
}

function say(message) {
  notice.textContent = message;
  clearTimeout(say.timer);
  say.timer = setTimeout(() => (notice.textContent = ''), 6000);
}

/** Run an action once, with its button disabled, and report errors. */
function doing(action) {
  return async (event) => {
    event.preventDefault();
    const button = event.submitter ?? event.currentTarget;
    button.disabled = true;
    try {
      await action(event);
    } catch (error) {
      say(error.message);
    } finally {
      button.disabled = false;
    }
  };
}

const field = (label, name, attributes = {}, tag = 'input') => h('label', {}, label, h(tag, { name, required: true, ...attributes }));
const values = (event) => Object.fromEntries(new FormData(event.target));
const button = (text, action, kind = 'button') => h(kind, { type: 'button', onclick: doing(action) }, text);
const money = (cents, currency) => new Intl.NumberFormat('en', { style: 'currency', currency }).format(cents / 100);
const size = (bytes) => (bytes < 1e6 ? `${Math.ceil(bytes / 1e3)} KB` : `${(bytes / 1e6).toFixed(1)} MB`);

function refreshIn(milliseconds) {
  clearTimeout(timer);
  timer = setTimeout(route, milliseconds);
}

/** Open a page, also if it is the current one. That alone does not change the address. */
function go(page) {
  if (location.hash === page) return route();
  location.hash = page;
}

// --- The shop ---------------------------------------------------------------
async function shopPage() {
  const products = await api('GET', '/products?limit=100');
  return [
    h('h1', {}, 'Files from independent makers'),
    h('p.quiet', {}, 'Pay once. The download link comes by email.'),
    products.items.length === 0 && h('p', {}, 'Nothing is for sale yet.'),
    h('div.shop', {}, products.items.map((product) => h('div.card', {},
      h('h3', {}, product.title),
      h('p.quiet', {}, `by ${product.seller_name} · ${size(product.file_size)}`),
      h('p', {}, product.description),
      h('div.row', {}, h('span.price', {}, money(product.price_cents, product.currency)),
        h('a.end', { href: `#/buy/${product.id}` }, 'Buy'))))),
  ];
}

async function buyPage(id) {
  const product = await api('GET', `/products/${id}`);
  // One key for this visit. Pressing the button again continues the same purchase.
  let key = crypto.randomUUID();
  let lastEmail = '';
  return h('div.card.narrow', {},
    h('h1', {}, product.title),
    h('p.quiet', {}, `by ${product.seller_name} · ${product.file_name}, ${size(product.file_size)}`),
    h('p.price', {}, money(product.price_cents, product.currency)),
    h('form', { onsubmit: doing(async (event) => {
      const { email } = values(event);
      if (lastEmail && lastEmail !== email) key = crypto.randomUUID();
      lastEmail = email;
      const purchase = await api('POST', `/products/${id}/purchases`, { email }, { 'Idempotency-Key': key });
      if (purchase.checkout_url) location.href = purchase.checkout_url;
      else await go(`#/purchase/${purchase.id}`); // it took too long, so it has expired
    }) },
    field('Where should we send it?', 'email', { type: 'email', autocomplete: 'email' }),
    h('button.main', {}, 'Continue to payment')));
}

const PURCHASE_STATUS = {
  pending: ['Waiting for your payment', 'This page updates by itself.'],
  paid: ['Thank you!', 'The download link is on its way to your email address.'],
  expired: ['Not paid', 'The payment was cancelled or took too long. Nothing was charged.'],
  refunding: ['Being refunded', 'Your money is on its way back.'],
  refunded: ['Refunded', 'Your money is on its way back.'],
  review: ['We are checking your payment', 'Somebody will look at it soon.'],
};

async function purchasePage(id) {
  const purchase = await api('GET', `/purchases/${id}`);
  if (purchase.status === 'pending') refreshIn(2000);
  const [title, text] = PURCHASE_STATUS[purchase.status];
  return h('div.card.narrow', {}, h('h1', {}, title), h('p', {}, purchase.title), h('p.quiet', {}, text),
    purchase.status === 'pending' && purchase.checkout_url && h('p', {}, h('a', { href: purchase.checkout_url }, 'Back to the payment page')),
    h('p', {}, h('a', { href: '#/' }, 'Back to the shop')));
}

// --- For sellers ------------------------------------------------------------
function logInPage() {
  const done = (path) => doing(async (event) => {
    seller = await api('POST', path, values(event));
    await go('#/sell');
  });
  return [
    h('div.card.narrow', {}, h('h1', {}, 'Log in'),
      h('form', { onsubmit: done('/sessions') },
        field('Email', 'email', { type: 'email', autocomplete: 'username' }),
        field('Password', 'password', { type: 'password', autocomplete: 'current-password' }),
        h('button.main', {}, 'Log in'))),
    h('details.narrow', {}, h('summary', {}, 'I am new here'),
      h('div.card', {}, h('form', { onsubmit: done('/accounts') },
        field('Name, as buyers see it', 'name', { maxLength: 100, autocomplete: 'name' }),
        field('Email', 'email', { type: 'email', autocomplete: 'username' }),
        field('Password, at least 12 characters', 'password', { type: 'password', minLength: 12, autocomplete: 'new-password' }),
        h('button.main', {}, 'Create account')))),
  ];
}

/** Send a file to the storage. XMLHttpRequest, because fetch does not report progress. */
function sendFile(upload, file, progress) {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open(upload.method, upload.url);
    for (const [name, value] of Object.entries(upload.headers)) request.setRequestHeader(name, value);
    request.upload.onprogress = (event) => { progress.value = event.loaded / event.total; };
    request.onload = () => (request.status < 300 ? resolve() : reject(new Error('The upload was refused.')));
    request.onerror = () => reject(new Error('The upload stopped. Try again.'));
    request.send(file);
  });
}

function newProductPage() {
  let product = null; // kept if the upload fails, so that trying again does not create a second one
  const progress = h('progress', { value: 0, hidden: true, ariaLabel: 'Upload' });
  return h('div.card.narrow', {}, h('h1', {}, 'New product'),
    h('form', { onsubmit: doing(async (event) => {
      const { title, description, price, file } = values(event);
      const details = { title, description, price_cents: Math.round(Number(price) * 100) };
      product = product
        ? await api('PATCH', `/my/products/${product.id}`, details)
        : await api('POST', '/my/products', details);
      const files = `/my/products/${product.id}/files`;
      const upload = await api('POST', files, { name: file.name, size: file.size });
      progress.hidden = false;
      await sendFile(upload, file, progress);
      await api('POST', `${files}/${upload.file_id}/finish`);
      await api('PATCH', `/my/products/${product.id}`, { published: true });
      await go('#/sell');
    }) },
    field('Title', 'title', { maxLength: 100 }),
    field('Description', 'description', { maxLength: 5000, required: false }, 'textarea'),
    field('Price', 'price', { type: 'number', min: 1, max: 10000, step: 0.01 }),
    field('File', 'file', { type: 'file' }),
    progress,
    h('button.main', {}, 'Publish')));
}

const SALE_STATUS = {
  pending: ['Not paid yet', 'quiet'], paid: ['Paid', 'good'], expired: ['Not paid', 'quiet'],
  refunding: ['Refunding…', 'warn'], refunded: ['Refunded', 'quiet'], review: ['Needs review', 'bad'],
};

async function sellerPage() {
  const [products, sales, balance] = await Promise.all([
    api('GET', '/my/products?limit=100'), api('GET', '/my/sales?limit=50'), api('GET', '/my/balance'),
  ]);
  if (sales.items.some((sale) => ['pending', 'refunding'].includes(sale.status))) refreshIn(4000);
  return [
    h('div.row', {}, h('h1', {}, seller.name),
      h('span.end.price', { title: 'What the platform owes you, after its fee' },
        balance.map((part) => money(part.amount_cents, part.currency)).join(' + ') || 'No sales yet')),
    h('div.row', {}, h('h2', {}, 'Products'), h('a.end', { href: '#/new' }, 'New product')),
    products.items.map((product) => h('div.card.row', {},
      h('div', {}, h('h3', {}, product.title),
        h('p.quiet', {}, `${product.published ? 'For sale' : 'Hidden'} · ${product.file_name ?? 'no file'}`)),
      h('span.end.price', {}, money(product.price_cents, product.currency)),
      product.file_name && button(product.published ? 'Hide' : 'Publish', async () => {
        await api('PATCH', `/my/products/${product.id}`, { published: !product.published });
        await route();
      }))),
    h('h2', {}, 'Sales'),
    sales.items.length === 0 ? h('p.quiet', {}, 'They appear here.') : h('table', {},
      h('thead', {}, h('tr', {}, h('th', {}, 'Product'), h('th.hide-small', {}, 'Buyer'), h('th', {}, 'Status'), h('th.number', {}, 'You get'), h('th'))),
      h('tbody', {}, sales.items.map((sale) => h('tr', {},
        h('td', {}, sale.title), h('td.hide-small', {}, sale.email),
        h(`td.${SALE_STATUS[sale.status][1]}`, {}, SALE_STATUS[sale.status][0], sale.problem && h('div.quiet', {}, sale.problem)),
        h('td.number', {}, sale.status === 'paid' ? money(sale.amount_cents - sale.fee_cents, sale.currency) : '–'),
        h('td.number', {}, sale.status === 'paid' && button('Refund', async () => {
          if (!confirm(`Give ${money(sale.amount_cents, sale.currency)} back to ${sale.email}?`)) return;
          await api('POST', `/my/sales/${sale.id}/refund`);
          await route();
        })))))),
  ];
}

// --- Pages ------------------------------------------------------------------
const PAGES = { '': shopPage, buy: buyPage, purchase: purchasePage, login: logInPage };
const SELLER_PAGES = { sell: sellerPage, new: newProductPage };

async function route() {
  const current = ++latestRoute;
  clearTimeout(timer);
  // Payment pages send people back to `/?purchase=…`.
  const returned = new URLSearchParams(location.search).get('purchase');
  if (returned) history.replaceState(null, '', `/#/purchase/${encodeURIComponent(returned)}`);
  const [, name = '', id] = location.hash.split('/');
  let content;
  try {
    if (SELLER_PAGES[name]) {
      seller ??= await api('GET', '/my/account').catch((error) => {
        if (error.status === 401) return null;
        throw error;
      });
      content = seller ? await SELLER_PAGES[name](id) : logInPage();
    } else {
      content = await (PAGES[name] ?? shopPage)(id);
    }
  } catch (error) {
    content = [h('h1', {}, 'That did not work'), h('p', {}, error.message), button('Try again', route)];
  }
  if (current !== latestRoute) return; // another page was opened in the meantime
  nav.replaceChildren(h('a', { href: '#/' }, 'Shop'), h('a', { href: '#/sell' }, 'Sell'));
  if (seller) {
    nav.append(button('Log out', async () => {
      await api('DELETE', '/sessions/current');
      seller = null;
      await go('#/');
    }));
  }
  main.replaceChildren(...[content].flat(2).filter(Boolean));
}

window.addEventListener('hashchange', route);
route();

// 兩個頁面共用的工具。所有來自資料庫的文字都要經過 esc()。
const KIND = document.body.dataset.kind;
const KEY = 'volunteer-system-' + KIND;
let session = null;
try { session = JSON.parse(sessionStorage.getItem(KEY)); } catch (e) { /* 無法儲存時，重新整理後需再登入 */ }
let flashes = [];

const esc = (v) => String(v ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

function setSession(s) {
  session = s;
  try { s ? sessionStorage.setItem(KEY, JSON.stringify(s)) : sessionStorage.removeItem(KEY); } catch (e) { /* 同上 */ }
}
const flash = (msg, kind = '') => flashes.push([kind, msg]);

async function api(action, params = {}) {
  if (!window.API_URL) throw new Error('尚未設定後端網址，請依照說明修改 config.js。');
  let out;
  try {
    // 不設定 Content-Type：Apps Script 不接受跨網域的預檢請求
    const res = await fetch(window.API_URL, { method: 'POST', body: JSON.stringify({ ...params, action, token: session?.token }) });
    out = await res.json();
  } catch (e) {
    throw new Error('連線失敗，請檢查網路後再試。');
  }
  if (!out.ok) {
    if (out.auth) setSession(null);
    throw new Error(out.error);
  }
  return out.data;
}

const when = (t) => {
  const week = '日一二三四五六'[new Date(t.start.slice(0, 10) + 'T12:00:00').getDay()];
  const end = t.start.slice(0, 10) === t.end.slice(0, 10) ? t.end.slice(11) : t.end.slice(5).replace('-', '/');
  return `${t.start.slice(0, 10).replace(/-/g, '/')}（${week}）${t.start.slice(11)}–${end}`;
};
const tag = (text, cls = '') => `<span class="tag ${cls}">${esc(text)}</span>`;
const statusTag = (r) => {
  if (r.late_cancel) return tag('臨時取消', 'bad');
  const [text, cls] = { claimed: ['已認領', ''], attended: ['已完成', ''], absent: ['缺席', 'bad'], cancelled: ['已取消', 'warn'] }[r.status];
  return tag(text, cls);
};
const table = (heads, rows, empty = '目前沒有資料') => rows.length
  ? `<div class="tablewrap"><table><tr>${heads.map((h) => `<th>${h}</th>`).join('')}</tr>${rows.map((r) => `<tr>${r.map((c) => `<td>${c}</td>`).join('')}</tr>`).join('')}</table></div>`
  : `<div class="card mute">${empty}</div>`;
const field = (label, name, type = 'text', value = '', extra = 'required') =>
  `<label>${label}<input name="${name}" type="${type}" value="${esc(value)}" ${extra}></label>`;
const passwordFields = field('密碼（至少 8 個字）', 'password', 'password', '', 'required minlength="8" autocomplete="new-password"')
  + field('再輸入一次密碼', 'password2', 'password', '', 'required autocomplete="new-password"');
const button = (label, act, id = '', cls = '', extra = '') =>
  `<button type="button" class="${cls}" data-act="${act}" data-id="${esc(id)}" ${extra}>${label}</button>`;

// 頁面各自提供 views（畫面）、forms（表單送出）、actions（按鈕）
let views, forms, actions, navHtml;
let drawing = 0;
const seen = new Map(); // 看過的頁面先顯示上次內容，背景再更新（有表單的頁面除外，避免蓋掉正在輸入的字）

async function render() {
  const turn = ++drawing;
  const [name, id] = location.hash.slice(2).split('/');
  document.body.classList.add('busy');
  const key = `${session?.token}|${location.hash}`;
  if (seen.has(key) && !flashes.length) document.querySelector('main').innerHTML = seen.get(key);
  let title = '', body = '';
  try {
    [title, body] = await (views[name] || views[''])(id);
  } catch (e) {
    // 登入過期時改畫登入頁
    if (!session && !flashes.length) { flash(e.message, 'bad'); document.body.classList.remove('busy'); return render(); }
    title = '無法載入'; flash(e.message, 'bad');
  }
  if (turn !== drawing) return;
  const brand = KIND === 'admin' ? '志工管理後台' : '志工任務平台';
  document.querySelector('header .in').innerHTML = `<b>${brand}</b>` + (session ? navHtml() + button('登出', 'logout') : '');
  document.querySelector('main').innerHTML = flashes.map(([k, t]) => `<div class="msg ${k}">${esc(t)}</div>`).join('')
    + `<h1>${esc(title)}</h1>${body}`;
  if (session && !body.includes('<form')) seen.set(key, `<h1>${esc(title)}</h1>${body}`);
  flashes = [];
  document.body.classList.remove('busy');
}

async function run(job) {
  if (document.body.classList.contains('busy')) return;
  document.body.classList.add('busy');
  let next;
  try { next = await job(); } catch (e) {
    // 失敗時保留表單內容，只在上方顯示訊息
    document.body.classList.remove('busy');
    if (!session) { flash(e.message, 'bad'); return render(); }
    document.querySelector('main').insertAdjacentHTML('afterbegin', `<div class="msg bad">${esc(e.message)}</div>`);
    scrollTo(0, 0);
    return;
  }
  document.body.classList.remove('busy');
  if (next !== undefined && location.hash !== next) location.hash = next; // hashchange 會重畫
  else render();
}

function start() {
  document.body.insertAdjacentHTML('afterbegin', '<div class="bar"></div>');
  addEventListener('hashchange', render);
  document.addEventListener('submit', (ev) => {
    ev.preventDefault();
    const el = ev.target;
    const data = Object.fromEntries(new FormData(el));
    run(async () => {
      if ('password2' in data && data.password !== data.password2) throw new Error('兩次輸入的密碼不一致。');
      return forms[el.dataset.form](data, el);
    });
  });
  document.addEventListener('click', (ev) => {
    const el = ev.target.closest('[data-act]');
    if (!el || (el.dataset.ask && !confirm(el.dataset.ask))) return;
    run(async () => {
      if (el.dataset.act === 'logout') { setSession(null); return '#/'; }
      return actions[el.dataset.act](el.dataset.id, el);
    });
  });
  render();
}

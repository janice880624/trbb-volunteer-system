/**
 * 志工登錄系統後端（Google Apps Script + Google Sheet）
 * 第一次使用：在編輯器上方選 setup 這個函式，按「執行」，再到「執行記錄」抄下設定碼。
 */
var TABLES = {
  volunteers: ['id', 'phone', 'name', 'password', 'created_at', 'blacklisted', 'strikes_reset_at', 'note', 'active'],
  admins: ['id', 'username', 'name', 'password', 'role', 'active', 'created_at'],
  tasks: ['id', 'title', 'description', 'location', 'start', 'end', 'capacity', 'owner_admin_id', 'status', 'created_at'],
  signups: ['id', 'task_id', 'volunteer_id', 'status', 'claimed_at', 'cancelled_at', 'late_cancel', 'marked_by', 'marked_at'],
  settings: ['key', 'value'],
  log: ['id', 'time', 'actor', 'action', 'detail'],
  templates: ['id', 'name', 'location', 'description', 'roles', 'created_at']
};
var DEFAULTS = { late_hours: '24', strike_limit: '3', noshow_counts: '0' };
var SESSION_SECONDS = 21600; // 6 小時（CacheService 上限）
var HASH_ROUNDS = 1000;
var memo = {};

function setup() {
  var book = SpreadsheetApp.getActiveSpreadsheet();
  Object.keys(TABLES).forEach(function (name) {
    var sh = book.getSheetByName(name) || book.insertSheet(name);
    // 全部當純文字，避免手機號碼的 0 被吃掉、時間被自動轉換
    sh.getRange(1, 1, sh.getMaxRows(), TABLES[name].length).setNumberFormat('@');
    if (sh.getLastRow() === 0) sh.getRange(1, 1, 1, TABLES[name].length).setValues([TABLES[name]]);
  });
  var props = PropertiesService.getScriptProperties();
  if (!props.getProperty('PEPPER')) props.setProperty('PEPPER', Utilities.getUuid() + Utilities.getUuid());
  if (load('admins').length === 0) {
    var code = Utilities.getUuid().slice(0, 8);
    props.setProperty('SETUP_CODE', code);
    Logger.log('設定碼：' + code);
  } else {
    Logger.log('已經有管理員，不需要設定碼。');
  }
}

// ───── 資料表 ─────
function sheet(name) {
  var book = SpreadsheetApp.getActiveSpreadsheet();
  var sh = book.getSheetByName(name);
  if (!sh) {
    sh = book.insertSheet(name);
    sh.getRange(1, 1, sh.getMaxRows(), TABLES[name].length).setNumberFormat('@');
    sh.getRange(1, 1, 1, TABLES[name].length).setValues([TABLES[name]]);
  }
  return sh;
}
function load(name) {
  if (!memo[name]) {
    var values = sheet(name).getDataRange().getDisplayValues();
    memo[name] = values.slice(1).map(function (row, i) {
      var o = { _row: i + 2 };
      TABLES[name].forEach(function (col, c) { o[col] = row[c] || ''; });
      return o;
    });
  }
  return memo[name];
}
function safe(v) {
  var s = v === undefined || v === null ? '' : String(v);
  return /^[=+\-@']/.test(s) ? "'" + s : s; // 避免被當成公式
}
function write(name, rowNumber, obj) {
  var range = sheet(name).getRange(rowNumber, 1, 1, TABLES[name].length);
  range.setNumberFormat('@');
  range.setValues([TABLES[name].map(function (col) { return safe(obj[col]); })]);
}
function insert(name, obj) {
  // 操作紀錄只會一直增加，用列號當編號，不必先讀整張表
  if (name === 'log') {
    var next = sheet(name).getLastRow() + 1;
    obj.id = String(next - 1);
    write(name, next, obj);
    return obj;
  }
  var rows = load(name);
  if (TABLES[name][0] === 'id') {
    obj.id = String(rows.reduce(function (m, r) { return Math.max(m, Number(r.id) || 0); }, 0) + 1);
  }
  obj._row = sheet(name).getLastRow() + 1;
  write(name, obj._row, obj);
  TABLES[name].forEach(function (col) { obj[col] = obj[col] === undefined ? '' : String(obj[col]); });
  rows.push(obj);
  return obj;
}
function update(name, row, changes) {
  Object.keys(changes).forEach(function (k) { row[k] = String(changes[k]); });
  write(name, row._row, row);
  return row;
}
function byId(name, id) {
  return load(name).filter(function (r) { return r.id === String(id); })[0];
}

// ───── 工具 ─────
function fail(message) { var e = new Error(message); e.user = true; throw e; }
function now() { return Utilities.formatDate(new Date(), 'Asia/Taipei', 'yyyy-MM-dd HH:mm:ss'); }
function toMs(s) { return new Date(s.replace(' ', 'T') + '+08:00').getTime(); }
function text(v, max) { return String(v === undefined || v === null ? '' : v).trim().slice(0, max || 100); }
function log(actor, action, detail) { insert('log', { time: now(), actor: actor, action: action, detail: detail || '' }); }

function hash(password, salt) {
  var key = salt + PropertiesService.getScriptProperties().getProperty('PEPPER');
  var sig = Utilities.computeHmacSha256Signature(password, key, Utilities.Charset.UTF_8);
  for (var i = 1; i < HASH_ROUNDS; i++) {
    sig = Utilities.computeHmacSha256Signature(Utilities.base64Encode(sig), key, Utilities.Charset.UTF_8);
  }
  return Utilities.base64Encode(sig);
}
function makePassword(pw) {
  pw = String(pw || '');
  if (pw.length < 8 || pw.length > 100) fail('密碼至少 8 個字。');
  var salt = Utilities.getUuid();
  return salt + '$' + hash(pw, salt);
}
function checkPassword(pw, stored) {
  var parts = stored.split('$');
  return hash(String(pw || ''), parts[0]) === parts[1];
}

// ───── 登入狀態 ─────
function startSession(kind, user) {
  var token = Utilities.getUuid() + Utilities.getUuid();
  CacheService.getScriptCache().put('s:' + token,
    JSON.stringify({ kind: kind, id: user.id, pw: user.password }), SESSION_SECONDS);
  return { token: token, name: user.name, role: user.role || '' };
}
function need(p, kind, superOnly) {
  var raw = p.token && CacheService.getScriptCache().get('s:' + p.token);
  var s = raw ? JSON.parse(raw) : null;
  var user = s && s.kind === kind ? byId(kind === 'admin' ? 'admins' : 'volunteers', s.id) : null;
  if (!user || user.active !== '1' || user.password !== s.pw) {
    var e = new Error('請重新登入。'); e.user = true; e.auth = true; throw e;
  }
  if (superOnly && user.role !== 'super') fail('只有總管理員可以操作。');
  return user;
}
function login(table, field, value, password) {
  var cache = CacheService.getScriptCache(), key = 'f:' + table + ':' + value;
  var count = Number(cache.get(key) || 0);
  if (count >= 5) fail('登入失敗次數過多，請 10 分鐘後再試。');
  var user = load(table).filter(function (u) { return u[field] === value; })[0];
  if (user && user.active === '1' && checkPassword(password, user.password)) {
    cache.remove(key);
    return user;
  }
  cache.put(key, String(count + 1), 600);
  fail('帳號或密碼錯誤。');
}

// ───── 規則 ─────
function settings() {
  var out = JSON.parse(JSON.stringify(DEFAULTS));
  load('settings').forEach(function (r) { out[r.key] = r.value; });
  return out;
}
function strikes(v) {
  var countNoShow = settings().noshow_counts === '1';
  return load('signups').filter(function (s) {
    if (s.volunteer_id !== v.id) return false;
    if (s.late_cancel === '1') return s.cancelled_at > v.strikes_reset_at;
    return countNoShow && s.status === 'absent' && s.marked_at > v.strikes_reset_at;
  }).length;
}
function refreshBlacklist(v) {
  if (v.blacklisted !== '1' && strikes(v) >= Number(settings().strike_limit)) {
    update('volunteers', v, { blacklisted: '1' });
    log('系統', '列入黑名單', v.name + '（' + v.phone + '）');
    return true;
  }
  return false;
}
function filled(taskId) {
  return load('signups').filter(function (s) { return s.task_id === taskId && s.status !== 'cancelled'; }).length;
}
function isLate(task) { return toMs(task.start) - Date.now() < Number(settings().late_hours) * 3600000; }
function started(task) { return toMs(task.start) <= Date.now(); }
function taskView(t) {
  return { id: t.id, title: t.title, description: t.description, location: t.location, start: t.start,
    end: t.end, capacity: Number(t.capacity), filled: filled(t.id), status: t.status,
    owner: t.owner_admin_id, started: started(t), late: isLate(t) };
}
function managedTask(admin, id) {
  var t = byId('tasks', id);
  if (!t || (admin.role !== 'super' && t.owner_admin_id !== admin.id)) fail('找不到任務，或您沒有權限。');
  return t;
}
function status(v) {
  var cfg = settings();
  return { name: v.name, blacklisted: v.blacklisted === '1', strikes: strikes(v),
    limit: Number(cfg.strike_limit), lateHours: Number(cfg.late_hours) };
}
function createAdmin(p, role) {
  var name = text(p.name, 40), username = text(p.username, 40);
  if (!name || !username) fail('請填寫姓名與帳號。');
  if (load('admins').some(function (a) { return a.username === username; })) fail('這個帳號已經存在。');
  var a = insert('admins', { username: username, name: name, role: role,
    password: makePassword(p.password), active: '1', created_at: now() });
  log(name, '建立管理員帳號', username);
  return a;
}

// 檢查任務的時間格式與先後順序
function period(p) {
  var start = text(p.start, 16).replace('T', ' '), end = text(p.end, 16).replace('T', ' ');
  var format = /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$/;
  if (!format.test(start) || !format.test(end) || isNaN(toMs(start)) || isNaN(toMs(end))) fail('時間格式不正確。');
  if (end <= start) fail('結束時間必須晚於開始時間。');
  return { start: start, end: end };
}
// 範本的組別：每行「組名 預設人數」
function parseRoles(input) {
  var roles = String(input || '').split('\n').map(function (line) { return line.trim(); }).filter(String).map(function (line) {
    var m = line.match(/^(.*?)[\s,，、:：]*(\d{1,3})?$/);
    var name = text(m[1], 30);
    if (!name) fail('每一行請寫「組名 人數」，例如：補給站 6');
    return { name: name, count: Number(m[2] || 0) };
  });
  if (!roles.length || roles.length > 20) fail('組別請填 1 到 20 個。');
  return roles;
}

// ───── API ─────
var API = {
  // 志工
  register: function (p) {
    var name = text(p.name, 40), phone = text(p.phone, 20).replace(/[\s-]/g, '');
    if (!name || !/^\+?\d{8,15}$/.test(phone)) fail('請填寫姓名與正確的手機號碼。');
    var cache = CacheService.getScriptCache(), n = Number(cache.get('register') || 0);
    if (n >= 100) fail('目前註冊人數過多，請稍後再試。');
    if (load('volunteers').some(function (v) { return v.phone === phone; })) fail('這個手機號碼已經註冊過，忘記密碼請聯絡管理員。');
    var v = insert('volunteers', { phone: phone, name: name, password: makePassword(p.password),
      created_at: now(), blacklisted: '0', active: '1' });
    cache.put('register', String(n + 1), 3600);
    log(name, '註冊', phone);
    return startSession('volunteer', v);
  },
  login: function (p) {
    return startSession('volunteer', login('volunteers', 'phone', text(p.phone, 20).replace(/[\s-]/g, ''), p.password));
  },
  home: function (p) {
    var v = need(p, 'volunteer');
    var mine = load('signups').filter(function (s) { return s.volunteer_id === v.id && s.status === 'claimed'; })
      .map(function (s) { return s.task_id; });
    var tasks = load('tasks').filter(function (t) { return t.status === 'open' && !started(t); })
      .sort(function (a, b) { return a.start < b.start ? -1 : 1; })
      .map(function (t) { var o = taskView(t); o.mine = mine.indexOf(t.id) >= 0; delete o.owner; return o; });
    return { me: status(v), tasks: tasks };
  },
  mine: function (p) {
    var v = need(p, 'volunteer');
    var records = load('signups').filter(function (s) { return s.volunteer_id === v.id; }).map(function (s) {
      return { id: s.id, status: s.status, late_cancel: s.late_cancel === '1', task: taskView(byId('tasks', s.task_id)) };
    }).sort(function (a, b) { return a.task.start < b.task.start ? 1 : -1; });
    return { me: status(v), records: records };
  },
  claim: function (p) {
    var v = need(p, 'volunteer'), t = byId('tasks', p.id);
    if (v.blacklisted === '1') fail('您目前在黑名單中，無法認領任務，請聯絡管理員。');
    if (!t || t.status !== 'open') fail('這個任務已不開放。');
    if (started(t)) fail('任務已經開始，無法認領。');
    var mine = load('signups').filter(function (s) { return s.volunteer_id === v.id && s.status === 'claimed'; });
    if (mine.some(function (s) { return s.task_id === t.id; })) fail('您已經認領過這個任務。');
    if (filled(t.id) >= Number(t.capacity)) fail('名額已滿。');
    mine.forEach(function (s) {
      var o = byId('tasks', s.task_id);
      if (t.start < o.end && o.start < t.end) fail('時間和您已認領的「' + o.title + '」重疊。');
    });
    insert('signups', { task_id: t.id, volunteer_id: v.id, status: 'claimed', claimed_at: now(), late_cancel: '0' });
    log(v.name, '認領任務', t.title);
    return {};
  },
  cancel: function (p) {
    var v = need(p, 'volunteer'), s = byId('signups', p.id);
    if (!s || s.volunteer_id !== v.id || s.status !== 'claimed') fail('找不到可取消的紀錄。');
    var t = byId('tasks', s.task_id);
    if (started(t)) fail('任務已經開始，無法取消，請聯絡管理員。');
    var late = isLate(t);
    update('signups', s, { status: 'cancelled', cancelled_at: now(), late_cancel: late ? '1' : '0' });
    log(v.name, late ? '臨時取消' : '取消認領', t.title);
    return { late: late, banned: late ? refreshBlacklist(v) : false };
  },

  // 管理員
  adminState: function () { return { needsSetup: load('admins').length === 0 }; },
  setup: function (p) {
    var props = PropertiesService.getScriptProperties();
    if (load('admins').length) fail('已經完成首次設定。');
    if (!p.code || text(p.code, 20) !== props.getProperty('SETUP_CODE')) fail('設定碼不正確。');
    var a = createAdmin(p, 'super');
    props.deleteProperty('SETUP_CODE');
    return startSession('admin', a);
  },
  adminLogin: function (p) {
    return startSession('admin', login('admins', 'username', text(p.username, 40), p.password));
  },
  tasks: function (p) {
    var a = need(p, 'admin');
    var names = {};
    load('admins').forEach(function (x) { names[x.id] = x.name; });
    var list = load('tasks').filter(function (t) { return a.role === 'super' || t.owner_admin_id === a.id; })
      .sort(function (x, y) { return x.start < y.start ? 1 : -1; })
      .map(function (t) {
        var o = taskView(t);
        o.ownerName = names[t.owner_admin_id] || '';
        o.unmarked = o.started && load('signups').some(function (s) { return s.task_id === t.id && s.status === 'claimed'; });
        return o;
      });
    var owners = a.role !== 'super' ? [] : load('admins').filter(function (x) { return x.active === '1'; })
      .map(function (x) { return { id: x.id, name: x.name }; });
    return { tasks: list, owners: owners, me: a.id };
  },
  saveTask: function (p) {
    var a = need(p, 'admin');
    var t = p.id ? managedTask(a, p.id) : null;
    var time = period(p), start = time.start, end = time.end;
    var cap = text(p.capacity, 4);
    if (!/^\d{1,3}$/.test(cap) || Number(cap) < 1) fail('人數必須是 1 到 999。');
    if (!text(p.title)) fail('請填寫任務名稱。');
    var owner = t ? t.owner_admin_id : a.id;
    if (a.role === 'super' && byId('admins', p.owner)) owner = String(p.owner);
    var data = { title: text(p.title, 60), location: text(p.location), description: text(p.description, 500),
      start: start, end: end, capacity: String(Number(cap)), owner_admin_id: owner };
    if (t) {
      if (t.status !== 'open') fail('已取消的任務不能修改。');
      if (Number(cap) < filled(t.id)) fail('人數不能少於已認領的人數。');
      update('tasks', t, data);
      log(a.name, '修改任務', data.title);
    } else {
      if (toMs(start) <= Date.now()) fail('開始時間必須是未來的時間。');
      data.status = 'open';
      data.created_at = now();
      insert('tasks', data);
      log(a.name, '新增任務', data.title);
    }
    return {};
  },
  templates: function (p) {
    var a = need(p, 'admin');
    var owners = a.role !== 'super' ? [] : load('admins').filter(function (x) { return x.active === '1'; })
      .map(function (x) { return { id: x.id, name: x.name }; });
    return { me: a.id, owners: owners, list: load('templates').map(function (t) {
      return { id: t.id, name: t.name, location: t.location, description: t.description, roles: JSON.parse(t.roles) };
    }) };
  },
  saveTemplate: function (p) {
    var a = need(p, 'admin', true), name = text(p.name, 40);
    if (!name) fail('請填寫範本名稱。');
    var data = { name: name, location: text(p.location), description: text(p.description, 500),
      roles: JSON.stringify(parseRoles(p.roles)) };
    var row = p.id ? byId('templates', p.id) : null;
    if (p.id && !row) fail('找不到這個範本。');
    if (row) update('templates', row, data);
    else { data.created_at = now(); insert('templates', data); }
    log(a.name, '儲存範本', name);
    return {};
  },
  deleteTemplate: function (p) {
    var a = need(p, 'admin', true), row = byId('templates', p.id);
    if (!row) fail('找不到這個範本。');
    sheet('templates').deleteRow(row._row);
    delete memo.templates;
    log(a.name, '刪除範本', row.name);
    return {};
  },
  publish: function (p) {
    var a = need(p, 'admin'), tpl = byId('templates', p.id);
    if (!tpl) fail('找不到這個範本。');
    var event = text(p.title, 30), time = period(p);
    if (!event) fail('請填寫活動名稱。');
    if (toMs(time.start) <= Date.now()) fail('開始時間必須是未來的時間。');
    var owner = a.role === 'super' && byId('admins', p.owner) ? String(p.owner) : a.id;
    // 全部檢查完才寫入，避免只發佈一半
    var wanted = JSON.parse(tpl.roles).map(function (role, i) {
      var n = text(p['count' + i], 4) || '0';
      if (!/^\d{1,3}$/.test(n)) fail('人數請填 0 到 999。');
      return { name: role.name, count: Number(n) };
    }).filter(function (role) { return role.count > 0; });
    if (!wanted.length) fail('至少要有一個組別的人數大於 0。');
    wanted.forEach(function (role) {
      insert('tasks', { title: event + '｜' + role.name, location: text(p.location), description: text(p.description, 500),
        start: time.start, end: time.end, capacity: String(role.count), owner_admin_id: owner,
        status: 'open', created_at: now() });
    });
    log(a.name, '用範本發佈任務', event + '（' + wanted.length + ' 組）');
    return { count: wanted.length };
  },
  taskDetail: function (p) {
    var a = need(p, 'admin'), t = managedTask(a, p.id);
    var people = load('signups').filter(function (s) { return s.task_id === t.id; }).map(function (s) {
      var v = byId('volunteers', s.volunteer_id);
      return { id: s.id, name: v.name, phone: v.phone, status: s.status, late_cancel: s.late_cancel === '1' };
    });
    return { task: taskView(t), people: people };
  },
  cancelTask: function (p) {
    var a = need(p, 'admin'), t = managedTask(a, p.id);
    if (t.status !== 'open' || started(t)) fail('這個任務已經開始或已取消。');
    update('tasks', t, { status: 'cancelled' });
    load('signups').forEach(function (s) {
      if (s.task_id === t.id && s.status === 'claimed') {
        update('signups', s, { status: 'cancelled', cancelled_at: now(), late_cancel: '0', marked_by: a.name });
      }
    });
    log(a.name, '取消任務', t.title);
    return {};
  },
  mark: function (p) {
    var a = need(p, 'admin'), s = byId('signups', p.id);
    var label = { attended: '出席', absent: '缺席', claimed: '還原未點名' }[p.result];
    if (!s || s.status === 'cancelled' || !label) fail('無法更新這筆紀錄。');
    var t = managedTask(a, s.task_id);
    if (p.result !== 'claimed' && !started(t)) fail('任務開始後才能點名。');
    update('signups', s, { status: p.result, marked_by: a.name, marked_at: now() });
    var v = byId('volunteers', s.volunteer_id);
    log(a.name, '點名：' + label, v.name + '／' + t.title);
    refreshBlacklist(v);
    return {};
  },
  volunteers: function (p) {
    need(p, 'admin');
    return { list: load('volunteers').map(function (v) {
      return { id: v.id, name: v.name, phone: v.phone, blacklisted: v.blacklisted === '1', strikes: strikes(v),
        done: load('signups').filter(function (s) { return s.volunteer_id === v.id && s.status === 'attended'; }).length };
    }) };
  },
  volunteer: function (p) {
    need(p, 'admin');
    var v = byId('volunteers', p.id);
    if (!v) fail('找不到志工。');
    return { id: v.id, name: v.name, phone: v.phone, note: v.note, blacklisted: v.blacklisted === '1', strikes: strikes(v),
      records: load('signups').filter(function (s) { return s.volunteer_id === v.id; }).map(function (s) {
        return { status: s.status, late_cancel: s.late_cancel === '1', task: taskView(byId('tasks', s.task_id)) };
      }) };
  },
  blacklist: function (p) {
    var a = need(p, 'admin', true), v = byId('volunteers', p.id), note = text(p.note);
    if (!v || !note) fail('請填寫原因。');
    if (p.to === '1') {
      update('volunteers', v, { blacklisted: '1', note: note });
      log(a.name, '手動列入黑名單', v.name + '：' + note);
    } else {
      update('volunteers', v, { blacklisted: '0', note: note, strikes_reset_at: now() });
      log(a.name, '解除黑名單', v.name + '：' + note);
    }
    return {};
  },
  resetPassword: function (p) {
    var a = need(p, 'admin', true), v = byId('volunteers', p.id);
    if (!v) fail('找不到志工。');
    var temp = Utilities.getUuid().replace(/-/g, '').slice(0, 10);
    update('volunteers', v, { password: makePassword(temp) });
    log(a.name, '重設志工密碼', v.name);
    return { temp: temp };
  },
  admins: function (p) {
    var me = need(p, 'admin', true);
    return { me: me.id, list: load('admins').map(function (a) {
      return { id: a.id, name: a.name, username: a.username, role: a.role, active: a.active === '1' };
    }) };
  },
  addAdmin: function (p) {
    need(p, 'admin', true);
    createAdmin(p, p.role === 'super' ? 'super' : 'normal');
    return {};
  },
  toggleAdmin: function (p) {
    var me = need(p, 'admin', true), a = byId('admins', p.id);
    if (!a || a.id === me.id) fail('無法變更這個帳號。');
    var on = a.active !== '1';
    update('admins', a, { active: on ? '1' : '0' });
    log(me.name, on ? '啟用管理員' : '停用管理員', a.username);
    return {};
  },
  changePassword: function (p) {
    var a = need(p, 'admin');
    if (!checkPassword(p.old, a.password)) fail('目前密碼不正確。');
    update('admins', a, { password: makePassword(p.password) });
    return startSession('admin', a);
  },
  getSettings: function (p) { need(p, 'admin', true); return settings(); },
  saveSettings: function (p) {
    var a = need(p, 'admin', true);
    var next = {};
    [['late_hours', 720], ['strike_limit', 99]].forEach(function (pair) {
      var v = text(p[pair[0]], 4);
      if (!/^\d{1,3}$/.test(v) || Number(v) < 1 || Number(v) > pair[1]) fail('請輸入合理的數字。');
      next[pair[0]] = String(Number(v));
    });
    next.noshow_counts = p.noshow_counts === '1' ? '1' : '0';
    Object.keys(next).forEach(function (key) {
      var row = load('settings').filter(function (r) { return r.key === key; })[0];
      if (row) update('settings', row, { value: next[key] });
      else insert('settings', { key: key, value: next[key] });
    });
    log(a.name, '修改設定', JSON.stringify(next));
    return {};
  },
  logs: function (p) {
    var a = need(p, 'admin');
    return { list: load('log').filter(function (r) { return a.role === 'super' || r.actor === a.name; })
      .slice(-200).reverse()
      .map(function (r) { return { time: r.time, actor: r.actor, action: r.action, detail: r.detail }; }) };
  }
};

// 這些操作不改試算表，可以同時處理，不用排隊
var READ_ONLY = ['adminState', 'login', 'adminLogin', 'home', 'mine', 'tasks', 'taskDetail',
  'volunteers', 'volunteer', 'admins', 'getSettings', 'logs'];

function doPost(e) {
  var lock = LockService.getScriptLock(), out;
  try {
    var p = JSON.parse(e.postData.contents);
    if (!Object.prototype.hasOwnProperty.call(API, p.action)) fail('不支援的操作。');
    // 一次只處理一個請求：檢查名額與寫入必須是同一個動作，才不會超收
    var writes = READ_ONLY.indexOf(p.action) < 0;
    if (writes && !lock.tryLock(25000)) fail('系統忙碌中，請稍後再試。');
    memo = {};
    var data = API[p.action](p);
    if (writes) SpreadsheetApp.flush();
    out = { ok: true, data: data };
  } catch (err) {
    if (!err.user) console.error(err.stack || err);
    out = { ok: false, auth: !!err.auth, error: err.user ? err.message : '系統發生錯誤，請稍後再試。' };
  } finally {
    if (lock.hasLock()) lock.releaseLock();
  }
  return ContentService.createTextOutput(JSON.stringify(out)).setMimeType(ContentService.MimeType.JSON);
}

function doGet() {
  return ContentService.createTextOutput('志工系統 API 運作中');
}

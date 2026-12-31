const isSuper = () => session?.role === 'super';
navHtml = () => '<a href="#/">任務</a><a href="#/publish">範本發佈</a><a href="#/volunteers">志工</a><a href="#/log">操作紀錄</a>'
  + (isSuper() ? '<a href="#/admins">管理員</a><a href="#/settings">設定</a>' : '')
  + '<a href="#/password">改密碼</a>';

async function loginPage() {
  const { needsSetup } = await api('adminState');
  if (needsSetup) {
    return ['首次設定', '<div class="card"><form data-form="setup">'
      + field('設定碼（在 Apps Script 執行 setup 後的記錄裡）', 'code') + field('您的姓名', 'name')
      + field('管理員帳號', 'username') + passwordFields + '<button>建立總管理員</button></form></div>'];
  }
  return ['管理員登入', '<div class="card"><form data-form="login">'
    + field('帳號', 'username') + field('密碼', 'password', 'password')
    + '<button>登入</button></form></div><p class="mute"><a href="index.html">回志工登入</a></p>'];
}
const guard = (fn) => async (id) => (session ? fn(id) : loginPage());

function taskForm(owners, current, t = {}) {
  const local = (s) => (s || '').replace(' ', 'T');
  const select = owners.length ? `<label>負責管理員<select name="owner">${owners.map((o) => `<option value="${esc(o.id)}"${o.id === (t.owner || current) ? ' selected' : ''}>${esc(o.name)}</option>`).join('')}</select></label>` : '';
  return `<div class="card"><form data-form="task" data-id="${esc(t.id || '')}">`
    + field('任務名稱', 'title', 'text', t.title, 'required maxlength="60"')
    + field('地點', 'location', 'text', t.location)
    + field('開始時間', 'start', 'datetime-local', local(t.start))
    + field('結束時間', 'end', 'datetime-local', local(t.end))
    + field('需要人數', 'capacity', 'number', t.capacity || 5, 'required min="1" max="999"')
    + `<label>說明<textarea name="description" rows="3" maxlength="500">${esc(t.description)}</textarea></label>`
    + select + '<button>儲存</button></form></div>';
}

views = {
  '': guard(async () => {
    const { tasks, owners, me } = await api('tasks');
    const rows = tasks.map((t) => [
      `<a href="#/task/${esc(t.id)}">${esc(t.title)}</a>`, when(t), `${t.filled}／${t.capacity}`, esc(t.ownerName),
      t.status === 'cancelled' ? tag('已取消', 'warn') : !t.started ? tag('招募中') : t.unmarked ? tag('待點名', 'bad') : tag('已結束'),
    ]);
    return ['任務管理', table(['任務', '時間', '人數', '負責人', '狀態'], rows, '還沒有任務，從下面新增第一個')
      + '<h2>新增任務</h2>' + taskForm(owners, me)];
  }),
  task: guard(async (id) => {
    const [{ task: t, people }, { owners, me }] = await Promise.all([api('taskDetail', { id }), api('tasks')]);
    const rows = people.map((p) => {
      let buttons = '';
      if (p.status !== 'cancelled') {
        buttons = !t.started ? '<span class="mute">開始後可點名</span>'
          : [['attended', '出席', ''], ['absent', '缺席', 'danger'], ['claimed', '還原', 'alt']]
            .filter(([r]) => r !== p.status)
            .map(([r, label, cls]) => button(label, 'mark', p.id, cls, `data-result="${r}"`)).join(' ');
      }
      return [esc(p.name), esc(p.phone), statusTag(p), buttons];
    });
    let body = `<div class="card mute">${when(t)}｜${esc(t.location)}</div><h2>認領名單</h2>`
      + table(['姓名', '手機', '狀態', '點名'], rows, '還沒有人認領');
    if (t.status === 'open') {
      body += '<h2>修改任務</h2>' + taskForm(owners, me, t);
      if (!t.started) body += button('取消這個任務', 'cancelTask', t.id, 'danger', 'data-ask="確定取消任務？已認領的志工會一併取消（不計次）。請記得另行通知他們。"');
    }
    return [t.title, body];
  }),
  publish: guard(async (id) => {
    const { list, owners, me } = await api('templates');
    const t = list.find((x) => x.id === id);
    if (!t) {
      const cards = list.map((x) => `<div class="card"><div class="row"><div><b>${esc(x.name)}</b><div class="mute">${x.roles.map((r) => esc(r.name)).join('、')}</div></div><div><a class="btn" href="#/publish/${esc(x.id)}">填人數發佈</a>${isSuper() ? ` <a class="btn alt" href="#/template/${esc(x.id)}">編輯</a>` : ''}</div></div></div>`).join('');
      const empty = `<div class="card mute">還沒有範本${isSuper() ? '' : '，請總管理員先建立'}</div>`;
      return ['範本發佈', (cards || empty) + (isSuper() ? '<p><a class="btn alt" href="#/template">新增範本</a></p>' : '')];
    }
    const select = owners.length ? `<label>負責管理員<select name="owner">${owners.map((o) => `<option value="${esc(o.id)}"${o.id === me ? ' selected' : ''}>${esc(o.name)}</option>`).join('')}</select></label>` : '';
    return [`發佈：${t.name}`, `<div class="card"><form data-form="publish" data-id="${esc(t.id)}">`
      + field('活動名稱', 'title', 'text', '', 'required maxlength="30"')
      + field('地點', 'location', 'text', t.location)
      + field('開始時間', 'start', 'datetime-local') + field('結束時間', 'end', 'datetime-local')
      + `<label>說明<textarea name="description" rows="3" maxlength="500">${esc(t.description)}</textarea></label>` + select
      + '<h2>各組需要人數</h2><p class="mute">填 0 代表這次不需要這一組。</p>'
      + t.roles.map((r, i) => field(esc(r.name), `count${i}`, 'number', r.count, 'required min="0" max="999" inputmode="numeric"')).join('')
      + '<button>發佈任務</button></form></div>'];
  }),
  template: guard(async (id) => {
    const t = (await api('templates')).list.find((x) => x.id === id);
    const v = t || { name: '活動志工', location: '', description: '', roles: [['報到組', 4], ['補給站', 6], ['交通指引', 4], ['物資組', 3], ['攝影', 1]].map(([name, count]) => ({ name, count })) };
    return [t ? '編輯範本' : '新增範本', `<div class="card"><form data-form="template" data-id="${esc(t ? t.id : '')}">`
      + field('範本名稱', 'name', 'text', v.name, 'required maxlength="40"')
      + field('預設地點（可不填）', 'location', 'text', v.location, '')
      + `<label>預設說明<textarea name="description" rows="2" maxlength="500">${esc(v.description)}</textarea></label>`
      + `<label>組別與預設人數（一行一組）<textarea name="roles" rows="7" required>${esc(v.roles.map((r) => `${r.name} ${r.count}`).join('\n'))}</textarea></label>`
      + '<button>儲存範本</button></form></div>'
      + (t ? button('刪除範本', 'deleteTemplate', t.id, 'danger', 'data-ask="確定刪除這個範本？已發佈的任務不受影響。"') : '')];
  }),
  volunteers: guard(async () => {
    const { list } = await api('volunteers');
    list.sort((a, b) => b.blacklisted - a.blacklisted);
    return ['志工名單', table(['姓名', '手機', '完成', '臨時取消', '狀態'], list.map((v) => [
      `<a href="#/volunteer/${esc(v.id)}">${esc(v.name)}</a>`, esc(v.phone), v.done, v.strikes,
      v.blacklisted ? tag('黑名單', 'bad') : tag('正常')]))];
  }),
  volunteer: guard(async (id) => {
    const v = await api('volunteer', { id });
    let body = `<div class="card">手機 ${esc(v.phone)}｜臨時取消 ${v.strikes} 次｜${v.blacklisted ? tag('黑名單', 'bad') : tag('正常')}<div class="mute">備註：${esc(v.note || '無')}</div></div>`;
    if (isSuper()) {
      body += `<div class="card"><form data-form="blacklist" data-id="${esc(v.id)}" data-to="${v.blacklisted ? '0' : '1'}">`
        + field('原因（會記在備註）', 'note', 'text', '', 'required maxlength="100"')
        + `<button>${v.blacklisted ? '解除黑名單並歸零次數' : '手動列入黑名單'}</button></form></div>`
        + button('重設密碼', 'reset', v.id, 'alt', 'data-ask="確定重設？系統會產生一組臨時密碼。"');
    }
    body += '<h2>任務紀錄</h2>' + table(['任務', '時間', '狀態'], v.records.map((r) => [esc(r.task.title), when(r.task), statusTag(r)]));
    return [v.name, body];
  }),
  log: guard(async () => {
    const { list } = await api('logs');
    return ['操作紀錄（最近 200 筆）', table(['時間', '操作者', '動作', '內容'], list.map((r) => [r.time, r.actor, r.action, r.detail].map(esc)))];
  }),
  admins: guard(async () => {
    const { list, me } = await api('admins');
    const rows = list.map((a) => [esc(a.name), esc(a.username), a.role === 'super' ? '總管理員' : '一般管理員', a.active ? '啟用中' : '已停用',
      a.id === me ? '' : button(a.active ? '停用' : '啟用', 'toggle', a.id, 'alt', `data-ask="${esc(`確定${a.active ? '停用' : '啟用'} ${a.name}？`)}"`)]);
    return ['管理員帳號', table(['姓名', '帳號', '權限', '狀態', ''], rows)
      + '<h2>新增管理員</h2><div class="card"><form data-form="addAdmin">' + field('姓名', 'name') + field('帳號', 'username')
      + '<label>權限<select name="role"><option value="normal">一般管理員（只管自己的任務）</option><option value="super">總管理員（全部權限）</option></select></label>'
      + passwordFields + '<button>新增</button></form></div>'];
  }),
  settings: guard(async () => {
    const c = await api('getSettings');
    return ['設定', '<div class="card"><form data-form="settings">'
      + field('開始前幾小時內取消，算臨時取消', 'late_hours', 'number', c.late_hours, 'required min="1" max="720"')
      + field('臨時取消幾次列入黑名單', 'strike_limit', 'number', c.strike_limit, 'required min="1" max="99"')
      + `<label>缺席（沒取消也沒到）是否計次<select name="noshow_counts"><option value="0">不計</option><option value="1"${c.noshow_counts === '1' ? ' selected' : ''}>計次</option></select></label>`
      + '<button>儲存</button></form></div>'];
  }),
  password: guard(async () => ['修改密碼', '<div class="card"><form data-form="password">'
    + field('目前密碼', 'old', 'password') + passwordFields + '<button>更新密碼</button></form></div>']),
};

forms = {
  login: async (d) => { setSession(await api('adminLogin', d)); return '#/'; },
  setup: async (d) => { setSession(await api('setup', d)); return '#/'; },
  task: async (d, el) => { await api('saveTask', { ...d, id: el.dataset.id }); flash('任務已儲存。'); },
  publish: async (d, el) => { const { count } = await api('publish', { ...d, id: el.dataset.id }); flash(`已發佈 ${count} 個任務。`); return '#/'; },
  template: async (d, el) => { await api('saveTemplate', { ...d, id: el.dataset.id }); flash('範本已儲存。'); return '#/publish'; },
  blacklist: async (d, el) => { await api('blacklist', { ...d, id: el.dataset.id, to: el.dataset.to }); },
  addAdmin: async (d) => { await api('addAdmin', d); flash('管理員已新增。'); },
  settings: async (d) => { await api('saveSettings', d); flash('設定已儲存。'); },
  password: async (d) => { setSession(await api('changePassword', d)); flash('密碼已更新。'); return '#/'; },
};

actions = {
  mark: async (id, el) => { await api('mark', { id, result: el.dataset.result }); },
  cancelTask: async (id) => { await api('cancelTask', { id }); flash('任務已取消。'); return '#/'; },
  deleteTemplate: async (id) => { await api('deleteTemplate', { id }); flash('範本已刪除。'); return '#/publish'; },
  reset: async (id) => { const { temp } = await api('resetPassword', { id }); flash(`臨時密碼：${temp}（只顯示這一次，請轉交本人）`); },
  toggle: async (id) => { await api('toggleAdmin', { id }); },
};

start();

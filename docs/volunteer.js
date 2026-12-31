navHtml = () => '<a href="#/">找任務</a><a href="#/me">我的紀錄</a>';

const loginPage = () => ['歡迎加入志工行列',
  '<div class="card"><h2>登入</h2><form data-form="login">'
  + field('手機號碼', 'phone', 'tel') + field('密碼', 'password', 'password') + '<button>登入</button></form></div>'
  + '<div class="card"><h2>第一次使用？註冊</h2><form data-form="register">'
  + field('姓名', 'name') + field('手機號碼', 'phone', 'tel') + passwordFields + '<button>註冊</button></form></div>'
  + '<p class="mute"><a href="admin.html">管理員登入</a></p>'];

function notice(me) {
  if (me.blacklisted) return '<div class="msg bad">您目前在黑名單中，無法認領新任務。如有疑問請聯絡管理員。</div>';
  const cls = me.strikes && me.strikes >= me.limit - 1 ? 'bad' : '';
  return `<div class="msg ${cls}">臨時取消（開始前 ${me.lateHours} 小時內）目前 ${me.strikes} 次，累計 ${me.limit} 次將列入黑名單。</div>`;
}

views = {
  '': async () => {
    if (!session) return loginPage();
    const { me, tasks } = await api('home');
    const cards = tasks.map((t) => {
      const left = Math.max(t.capacity - t.filled, 0);
      let action;
      if (t.mine) action = tag('已認領');
      else if (me.blacklisted || !left) action = `<button disabled>${left ? '無法認領' : '名額已滿'}</button>`;
      else {
        const warn = t.late ? '\n注意：此任務即將開始，認領後若取消會記一次臨時取消。' : '';
        action = button('認領', 'claim', t.id, '', `data-ask="${esc(`確定認領「${t.title}」？${warn}`)}"`);
      }
      return `<div class="card"><div class="row"><div><b>${esc(t.title)}</b><div class="mute">${when(t)}｜${esc(t.location)}｜剩 ${left}／${t.capacity} 名</div><div>${esc(t.description)}</div></div>${action}</div></div>`;
    }).join('');
    return ['開放認領的任務', notice(me) + (cards || '<div class="card mute">目前沒有開放的任務</div>')];
  },
  me: async () => {
    if (!session) return loginPage();
    const { me, records } = await api('mine');
    const done = records.filter((r) => r.status === 'attended');
    const hours = done.reduce((sum, r) => sum + (new Date(r.task.end.replace(' ', 'T')) - new Date(r.task.start.replace(' ', 'T'))) / 3600000, 0);
    const upcoming = [], history = [];
    records.forEach((r) => {
      const t = r.task, row = [esc(t.title), when(t), esc(t.location)];
      if (r.status === 'claimed' && !t.started) {
        const ask = t.late ? '現在取消會記一次「臨時取消」，確定嗎？' : '確定取消？';
        upcoming.push([...row, button('取消', 'cancel', r.id, 'danger', `data-ask="${ask}"`)]);
      } else history.push([...row, r.status === 'claimed' ? tag('待點名', 'warn') : statusTag(r)]);
    });
    return [`${me.name} 的紀錄`, notice(me)
      + `<div class="stats"><div class="card"><b>${done.length}</b>完成任務</div><div class="card"><b>${Math.round(hours * 10) / 10}</b>服務時數</div></div>`
      + '<h2>即將參加</h2>' + table(['任務', '時間', '地點', ''], upcoming)
      + '<h2>歷史紀錄</h2>' + table(['任務', '時間', '地點', '狀態'], history)];
  },
};

forms = {
  login: async (d) => { setSession(await api('login', d)); return '#/'; },
  register: async (d) => { setSession(await api('register', d)); return '#/'; },
};

actions = {
  claim: async (id) => { await api('claim', { id }); flash('認領成功！'); return '#/me'; },
  cancel: async (id) => {
    const { late, banned } = await api('cancel', { id });
    flash(late ? '已取消，並記一次臨時取消。' : '已取消認領。', late ? 'bad' : '');
    if (banned) flash('臨時取消次數已達上限，您已列入黑名單。', 'bad');
  },
};

start();

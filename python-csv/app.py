"""志工登錄系統。執行：python3 app.py  （只需要 Python 3.9 以上，不用安裝套件）"""
import argparse
import os
import re
import secrets
import time
import traceback
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import logic
import views as V
from logic import RuleError
from store import LOCK, TABLES, Store

SESSIONS = {}   # sid -> dict；重開程式後需要重新登入
FAILS = {}      # 帳號 -> [失敗次數, 第一次失敗時間]
SESSION_SECONDS = 12 * 3600
ROUTES = []
DB = None
SETUP_CODE = secrets.token_hex(4)
SECURE_COOKIE = False


def route(method, pattern, who=None):
    """who: None=不限, volunteer, admin, super"""
    def wrap(fn):
        ROUTES.append((method, re.compile("^" + pattern + "$"), who, fn))
        return fn
    return wrap


class Redirect(Exception):
    def __init__(self, to):
        self.to = to


class NotFound(Exception):
    pass


class Ctx:
    def __init__(self, session, data):
        self.session = session
        self.data = data
        self.csrf = session["csrf"]
        self.kind = session.get("kind")
        self.user = None
        if self.kind:
            table = "admins" if self.kind == "admin" else "volunteers"
            user = DB.get(table, session["uid"])
            # 停用或改密碼後，舊的登入立即失效
            if user and user["active"] == "1" and user["password"] == session["pw"]:
                self.user = user
            else:
                self.kind = None
        self.flashes = []
        self.new_sid = None

    def get(self, name, limit=200):
        return self.data.get(name, "").strip()[:limit]

    def flash(self, text, kind=""):
        self.session.setdefault("flash", []).append((kind, text))

    def login(self, kind, user):
        """登入時換一組新的 session，避免沿用舊的。"""
        self.new_sid = secrets.token_urlsafe(32)
        SESSIONS[self.new_sid] = {"csrf": secrets.token_urlsafe(16), "kind": kind,
                                  "uid": user["id"], "pw": user["password"],
                                  "until": time.time() + SESSION_SECONDS,
                                  "flash": self.session.pop("flash", [])}


def check_login(table, field, value, password):
    key = f"{table}:{value}"
    count, since = FAILS.get(key, (0, 0))
    if count >= 5 and time.time() - since < 600:
        raise RuleError("登入失敗次數過多，請 10 分鐘後再試。")
    user = next((u for u in DB.load(table) if u[field] == value), None)
    if user and user["active"] == "1" and logic.check_password(password, user["password"]):
        FAILS.pop(key, None)
        return user
    if time.time() - since >= 600:
        count, since = 0, time.time()
    FAILS[key] = (count + 1, since)
    raise RuleError("帳號或密碼錯誤。")


def new_password(ctx):
    pw = ctx.data.get("password", "")
    if not 8 <= len(pw) <= 100:
        raise RuleError("密碼至少 8 個字。")
    if pw != ctx.data.get("password2", ""):
        raise RuleError("兩次輸入的密碼不一致。")
    return logic.hash_password(pw)


PASSWORD_FIELDS = (V.field("密碼（至少 8 個字）", "password", type="password",
                           extra='required minlength="8" autocomplete="new-password"')
                   + V.field("再輸入一次密碼", "password2", type="password",
                             extra='required autocomplete="new-password"'))


# ───────────────────────── 志工端 ─────────────────────────

@route("GET", "/login")
def login_page(ctx):
    body = ('<div class="card"><h2>登入</h2>' + V.form(ctx, "/login",
            V.field("手機號碼", "phone", type="tel") +
            V.field("密碼", "password", type="password") +
            "<button>登入</button>", cls="") + "</div>"
            '<div class="card"><h2>第一次使用？註冊</h2>' + V.form(ctx, "/register",
            V.field("姓名", "name") + V.field("手機號碼", "phone", type="tel") +
            PASSWORD_FIELDS + "<button>註冊</button>", cls="") + "</div>"
            '<p class="mute"><a href="/admin/login">管理員登入</a></p>')
    return V.page(ctx, "歡迎加入志工行列", body)


@route("POST", "/login")
def login(ctx):
    v = check_login("volunteers", "phone", ctx.get("phone"), ctx.data.get("password", ""))
    ctx.login("volunteer", v)
    raise Redirect("/")


@route("POST", "/register")
def register(ctx):
    name, phone = ctx.get("name", 40), re.sub(r"[\s-]", "", ctx.get("phone", 20))
    if not name or not re.fullmatch(r"\+?\d{8,15}", phone):
        raise RuleError("請填寫姓名與正確的手機號碼。")
    if any(v["phone"] == phone for v in DB.load("volunteers")):
        raise RuleError("這個手機號碼已經註冊過，忘記密碼請聯絡管理員。")
    v = DB.insert("volunteers", {"phone": phone, "name": name, "password": new_password(ctx),
                                 "created_at": logic.stamp(), "blacklisted": "0", "active": "1"})
    logic.log(DB, name, "註冊", phone)
    ctx.login("volunteer", v)
    raise Redirect("/")


@route("POST", "/logout")
def logout(ctx):
    was_admin = ctx.kind == "admin"
    ctx.session.clear()
    ctx.session.update(csrf=secrets.token_urlsafe(16), until=0)
    raise Redirect("/admin/login" if was_admin else "/login")


def strike_notice(v):
    cfg = logic.settings(DB)
    n, limit = logic.strikes(DB, v), int(cfg["strike_limit"])
    if v["blacklisted"] == "1":
        return '<div class="msg bad">您目前在黑名單中，無法認領新任務。如有疑問請聯絡管理員。</div>'
    cls = "bad" if n >= limit - 1 and n else ""
    return (f'<div class="msg {cls}">臨時取消（開始前 {cfg["late_hours"]} 小時內）'
            f"目前 {n} 次，累計 {limit} 次將列入黑名單。</div>")


@route("GET", "/", "volunteer")
def home(ctx):
    signups = DB.load("signups")
    mine = {s["task_id"] for s in signups
            if s["volunteer_id"] == ctx.user["id"] and s["status"] == "claimed"}
    tasks = sorted((t for t in DB.load("tasks")
                    if t["status"] == "open" and logic.parse(t["start"]) > logic.now()),
                   key=lambda t: t["start"])
    cards = []
    for t in tasks:
        left = max(int(t["capacity"]) - logic.filled(t["id"], signups), 0)
        if t["id"] in mine:
            action = '<span class="tag">已認領</span>'
        elif ctx.user["blacklisted"] == "1" or not left:
            action = f'<button disabled>{"名額已滿" if not left else "無法認領"}</button>'
        else:
            late = "\n注意：此任務即將開始，認領後若取消會記一次臨時取消。" if logic.is_late(DB, t) else ""
            action = V.form(ctx, f"/claim/{t['id']}", "<button>認領</button>",
                            f"確定認領「{t['title']}」？{late}")
        cards.append(
            f'<div class="card"><div class="row"><div><b>{V.e(t["title"])}</b>'
            f'<div class="mute">{V.when(t)}｜{V.e(t["location"])}｜剩 {left}／{V.e(t["capacity"])} 名</div>'
            f'<div>{V.e(t["description"])}</div></div>{action}</div></div>')
    body = strike_notice(ctx.user) + ("".join(cards) or '<div class="card mute">目前沒有開放的任務</div>')
    return V.page(ctx, "開放認領的任務", body)


@route("POST", r"/claim/(\d+)", "volunteer")
def claim(ctx, task_id):
    logic.claim(DB, ctx.user["id"], task_id)
    ctx.flash("認領成功！")
    raise Redirect("/me")


@route("POST", r"/cancel/(\d+)", "volunteer")
def cancel(ctx, signup_id):
    late, banned = logic.cancel(DB, ctx.user["id"], signup_id)
    ctx.flash("已取消，並記一次臨時取消。" if late else "已取消認領。", "bad" if late else "")
    if banned:
        ctx.flash("臨時取消次數已達上限，您已列入黑名單。", "bad")
    raise Redirect("/me")


@route("GET", "/me", "volunteer")
def me(ctx):
    tasks = {t["id"]: t for t in DB.load("tasks")}
    mine = [s for s in DB.load("signups") if s["volunteer_id"] == ctx.user["id"]]
    mine.sort(key=lambda s: tasks[s["task_id"]]["start"], reverse=True)
    done = [s for s in mine if s["status"] == "attended"]
    total = sum(logic.hours(tasks[s["task_id"]]) for s in done)
    upcoming, history = [], []
    for s in mine:
        t = tasks[s["task_id"]]
        row = [V.e(t["title"]), V.when(t), V.e(t["location"])]
        if s["status"] == "claimed" and logic.parse(t["start"]) > logic.now():
            ask = "確定取消？"
            if logic.is_late(DB, t):
                ask = "現在取消會記一次「臨時取消」，確定嗎？"
            upcoming.append(row + [V.form(ctx, f"/cancel/{s['id']}",
                                          '<button class="danger">取消</button>', ask)])
        else:
            tag = V.status_tag(s)
            if s["status"] == "claimed":
                tag = '<span class="tag warn">待點名</span>'
            history.append(row + [tag])
    body = (strike_notice(ctx.user) +
            f'<div class="stats"><div class="card"><b>{len(done)}</b>完成任務</div>'
            f'<div class="card"><b>{total:g}</b>服務時數</div></div>'
            "<h2>即將參加</h2>" + V.table(["任務", "時間", "地點", ""], upcoming) +
            "<h2>歷史紀錄</h2>" + V.table(["任務", "時間", "地點", "狀態"], history))
    return V.page(ctx, f"{ctx.user['name']} 的紀錄", body)


# ───────────────────────── 管理員端 ─────────────────────────

@route("GET", "/setup")
def setup_page(ctx):
    if DB.load("admins"):
        raise Redirect("/admin/login")
    body = '<div class="card">' + V.form(ctx, "/setup",
           V.field("設定碼（顯示在啟動程式的視窗裡）", "code") +
           V.field("您的姓名", "name") + V.field("管理員帳號", "username") +
           PASSWORD_FIELDS + "<button>建立總管理員</button>", cls="") + "</div>"
    return V.page(ctx, "首次設定", body)


@route("POST", "/setup")
def setup(ctx):
    if DB.load("admins"):
        raise Redirect("/admin/login")
    if not secrets.compare_digest(ctx.get("code").encode(), SETUP_CODE.encode()):
        raise RuleError("設定碼不正確。")
    admin = create_admin(ctx, "super")
    ctx.login("admin", admin)
    raise Redirect("/admin")


def create_admin(ctx, role):
    name, username = ctx.get("name", 40), ctx.get("username", 40)
    if not name or not username:
        raise RuleError("請填寫姓名與帳號。")
    if any(a["username"] == username for a in DB.load("admins")):
        raise RuleError("這個帳號已經存在。")
    admin = DB.insert("admins", {"username": username, "name": name, "role": role,
                                 "password": new_password(ctx), "active": "1",
                                 "created_at": logic.stamp()})
    logic.log(DB, name, "建立管理員帳號", username)
    return admin


@route("GET", "/admin/login")
def admin_login_page(ctx):
    if not DB.load("admins"):
        raise Redirect("/setup")
    body = '<div class="card">' + V.form(ctx, "/admin/login",
           V.field("帳號", "username") + V.field("密碼", "password", type="password") +
           "<button>登入</button>", cls="") + '</div><p class="mute"><a href="/login">回志工登入</a></p>'
    return V.page(ctx, "管理員登入", body)


@route("POST", "/admin/login")
def admin_login(ctx):
    a = check_login("admins", "username", ctx.get("username"), ctx.data.get("password", ""))
    ctx.login("admin", a)
    raise Redirect("/admin")


def managed_task(ctx, task_id):
    """一般管理員只能動自己負責的任務。"""
    task = DB.get("tasks", task_id)
    if not task or (ctx.user["role"] != "super" and task["owner_admin_id"] != ctx.user["id"]):
        raise NotFound()
    return task


def task_form(ctx, action, task=None):
    t = task or {}
    value = lambda k: t.get(k, "")
    local = lambda k: value(k)[:16].replace(" ", "T")
    owner = ""
    if ctx.user["role"] == "super":
        current = value("owner_admin_id") or ctx.user["id"]
        options = "".join(
            f'<option value="{a["id"]}"{" selected" if a["id"] == current else ""}>{V.e(a["name"])}</option>'
            for a in DB.load("admins") if a["active"] == "1" or a["id"] == current)
        owner = f'<label>負責管理員<select name="owner">{options}</select></label>'
    return V.form(ctx, action,
                  V.field("任務名稱", "title", value("title"), extra='required maxlength="60"') +
                  V.field("地點", "location", value("location")) +
                  V.field("開始時間", "start", local("start"), "datetime-local") +
                  V.field("結束時間", "end", local("end"), "datetime-local") +
                  V.field("需要人數", "capacity", value("capacity") or "5", "number",
                          'required min="1" max="999"') +
                  f'<label>說明<textarea name="description" rows="3" maxlength="500">{V.e(value("description"))}</textarea></label>'
                  + owner + "<button>儲存</button>", cls="")


def read_task(ctx):
    start, end = logic.parse(ctx.get("start")), logic.parse(ctx.get("end"))
    if end <= start:
        raise RuleError("結束時間必須晚於開始時間。")
    cap = ctx.get("capacity")
    if not (re.fullmatch(r"[0-9]{1,3}", cap) and int(cap) >= 1):
        raise RuleError("人數必須是 1 到 999。")
    if not ctx.get("title"):
        raise RuleError("請填寫任務名稱。")
    owner = ctx.user["id"]
    if ctx.user["role"] == "super" and DB.get("admins", ctx.get("owner")):
        owner = ctx.get("owner")
    return {"title": ctx.get("title", 60), "location": ctx.get("location", 100),
            "description": ctx.get("description", 500), "start": start.strftime(logic.FMT),
            "end": end.strftime(logic.FMT), "capacity": str(int(cap)), "owner_admin_id": owner}


@route("GET", "/admin", "admin")
def admin_home(ctx):
    signups = DB.load("signups")
    names = {a["id"]: a["name"] for a in DB.load("admins")}
    tasks = [t for t in DB.load("tasks")
             if ctx.user["role"] == "super" or t["owner_admin_id"] == ctx.user["id"]]
    tasks.sort(key=lambda t: t["start"], reverse=True)
    rows = []
    for t in tasks:
        if t["status"] == "cancelled":
            state = '<span class="tag warn">已取消</span>'
        elif logic.parse(t["start"]) > logic.now():
            state = '<span class="tag">招募中</span>'
        elif any(s["task_id"] == t["id"] and s["status"] == "claimed" for s in signups):
            state = '<span class="tag bad">待點名</span>'
        else:
            state = '<span class="tag">已結束</span>'
        rows.append([f'<a href="/admin/task/{t["id"]}">{V.e(t["title"])}</a>', V.when(t),
                     f'{logic.filled(t["id"], signups)}／{V.e(t["capacity"])}',
                     V.e(names.get(t["owner_admin_id"], "")), state])
    body = (V.table(["任務", "時間", "人數", "負責人", "狀態"], rows, "還沒有任務，從下面新增第一個") +
            '<h2>新增任務</h2><div class="card">' + task_form(ctx, "/admin/task/new") + "</div>")
    return V.page(ctx, "任務管理", body)


@route("POST", "/admin/task/new", "admin")
def task_new(ctx):
    data = read_task(ctx)
    if logic.parse(data["start"]) <= logic.now():
        raise RuleError("開始時間必須是未來的時間。")
    t = DB.insert("tasks", dict(data, status="open", created_at=logic.stamp()))
    logic.log(DB, ctx.user["name"], "新增任務", t["title"])
    ctx.flash("任務已新增。")
    raise Redirect("/admin")


@route("GET", r"/admin/task/(\d+)", "admin")
def task_page(ctx, task_id):
    t = managed_task(ctx, task_id)
    people = {v["id"]: v for v in DB.load("volunteers")}
    started = logic.parse(t["start"]) <= logic.now()
    rows = []
    for s in DB.load("signups"):
        if s["task_id"] != t["id"]:
            continue
        v = people[s["volunteer_id"]]
        buttons = ""
        if started and s["status"] != "cancelled":
            for result, label, cls in (("attended", "出席", ""), ("absent", "缺席", "danger"),
                                       ("claimed", "還原", "alt")):
                if s["status"] != result:
                    buttons += V.form(ctx, f"/admin/mark/{s['id']}",
                                      f'<input type="hidden" name="result" value="{result}">'
                                      f'<button class="{cls}">{label}</button>') + " "
        rows.append([V.e(v["name"]), V.e(v["phone"]), V.status_tag(s),
                     buttons or '<span class="mute">開始後可點名</span>' if s["status"] != "cancelled" else ""])
    body = f'<div class="card mute">{V.when(t)}｜{V.e(t["location"])}</div>'
    body += "<h2>認領名單</h2>" + V.table(["姓名", "手機", "狀態", "點名"], rows, "還沒有人認領")
    if t["status"] == "open":
        body += '<h2>修改任務</h2><div class="card">' + task_form(ctx, f"/admin/task/{t['id']}", t) + "</div>"
        if not started:
            body += V.form(ctx, f"/admin/task/{t['id']}/cancel",
                           '<button class="danger">取消這個任務</button>',
                           "確定取消任務？已認領的志工會一併取消（不計次）。請記得另行通知他們。")
    return V.page(ctx, t["title"], body)


@route("POST", r"/admin/task/(\d+)", "admin")
def task_save(ctx, task_id):
    t = managed_task(ctx, task_id)
    data = read_task(ctx)
    if t["status"] != "open":
        raise RuleError("已取消的任務不能修改。")
    if int(data["capacity"]) < logic.filled(t["id"], DB.load("signups")):
        raise RuleError("人數不能少於已認領的人數。")
    DB.update("tasks", t["id"], **data)
    logic.log(DB, ctx.user["name"], "修改任務", data["title"])
    ctx.flash("已儲存。若改了時間或地點，請通知已認領的志工。")
    raise Redirect(f"/admin/task/{t['id']}")


@route("POST", r"/admin/task/(\d+)/cancel", "admin")
def task_cancel(ctx, task_id):
    t = managed_task(ctx, task_id)
    if t["status"] != "open" or logic.parse(t["start"]) <= logic.now():
        raise RuleError("這個任務已經開始或已取消。")
    logic.cancel_task(DB, ctx.user, t["id"])
    ctx.flash("任務已取消。")
    raise Redirect("/admin")


@route("POST", r"/admin/mark/(\d+)", "admin")
def mark(ctx, signup_id):
    s = DB.get("signups", signup_id)
    if not s:
        raise NotFound()
    managed_task(ctx, s["task_id"])
    logic.mark(DB, ctx.user, s["id"], ctx.get("result"))
    raise Redirect(f"/admin/task/{s['task_id']}")


@route("GET", "/admin/volunteers", "admin")
def volunteers(ctx):
    signups = DB.load("signups")
    people = DB.load("volunteers")
    people.sort(key=lambda v: (v["blacklisted"] != "1", v["name"]))
    rows = []
    for v in people:
        done = sum(1 for s in signups if s["volunteer_id"] == v["id"] and s["status"] == "attended")
        state = ('<span class="tag bad">黑名單</span>' if v["blacklisted"] == "1"
                 else '<span class="tag">正常</span>')
        rows.append([f'<a href="/admin/volunteer/{v["id"]}">{V.e(v["name"])}</a>', V.e(v["phone"]),
                     done, logic.strikes(DB, v, signups), state])
    return V.page(ctx, "志工名單", V.table(["姓名", "手機", "完成", "臨時取消", "狀態"], rows))


@route("GET", r"/admin/volunteer/(\d+)", "admin")
def volunteer_page(ctx, vid):
    v = DB.get("volunteers", vid)
    if not v:
        raise NotFound()
    tasks = {t["id"]: t for t in DB.load("tasks")}
    rows = [[V.e(tasks[s["task_id"]]["title"]), V.when(tasks[s["task_id"]]), V.status_tag(s),
             V.e(s["cancelled_at"])]
            for s in DB.load("signups") if s["volunteer_id"] == v["id"]]
    banned = v["blacklisted"] == "1"
    body = (f'<div class="card">手機 {V.e(v["phone"])}｜臨時取消 {logic.strikes(DB, v)} 次｜'
            f'{"<span class=\'tag bad\'>黑名單</span>" if banned else "<span class=\'tag\'>正常</span>"}'
            f'<div class="mute">備註：{V.e(v["note"]) or "無"}</div></div>')
    if ctx.user["role"] == "super":
        label = "解除黑名單並歸零次數" if banned else "手動列入黑名單"
        body += ('<div class="card">' + V.form(ctx, f"/admin/volunteer/{v['id']}/blacklist",
                 V.field("原因（會記在備註）", "note", extra='required maxlength="100"') +
                 f'<input type="hidden" name="to" value="{"0" if banned else "1"}">'
                 f"<button>{label}</button>", cls="") + "</div>")
        body += V.form(ctx, f"/admin/volunteer/{v['id']}/reset", '<button class="alt">重設密碼</button>',
                       "確定重設？系統會產生一組臨時密碼。")
    body += "<h2>任務紀錄</h2>" + V.table(["任務", "時間", "狀態", "取消時間"], rows)
    return V.page(ctx, v["name"], body)


@route("POST", r"/admin/volunteer/(\d+)/blacklist", "super")
def blacklist(ctx, vid):
    v = DB.get("volunteers", vid)
    if not v:
        raise NotFound()
    note = ctx.get("note", 100)
    if ctx.get("to") == "1":
        DB.update("volunteers", vid, blacklisted="1", note=note)
        logic.log(DB, ctx.user["name"], "手動列入黑名單", f"{v['name']}：{note}")
    else:
        DB.update("volunteers", vid, blacklisted="0", note=note, strikes_reset_at=logic.stamp())
        logic.log(DB, ctx.user["name"], "解除黑名單", f"{v['name']}：{note}")
    raise Redirect(f"/admin/volunteer/{vid}")


@route("POST", r"/admin/volunteer/(\d+)/reset", "super")
def reset_password(ctx, vid):
    v = DB.get("volunteers", vid)
    if not v:
        raise NotFound()
    temp = secrets.token_urlsafe(8)
    DB.update("volunteers", vid, password=logic.hash_password(temp))
    logic.log(DB, ctx.user["name"], "重設志工密碼", v["name"])
    ctx.flash(f"臨時密碼：{temp}（只顯示這一次，請轉交本人）")
    raise Redirect(f"/admin/volunteer/{vid}")


@route("GET", "/admin/admins", "super")
def admins(ctx):
    rows = []
    for a in DB.load("admins"):
        toggle = ""
        if a["id"] != ctx.user["id"]:
            label = "停用" if a["active"] == "1" else "啟用"
            toggle = V.form(ctx, f"/admin/admins/{a['id']}/toggle", f'<button class="alt">{label}</button>',
                            f"確定{label} {a['name']}？")
        rows.append([V.e(a["name"]), V.e(a["username"]),
                     "總管理員" if a["role"] == "super" else "一般管理員",
                     "啟用中" if a["active"] == "1" else "已停用", toggle])
    body = (V.table(["姓名", "帳號", "權限", "狀態", ""], rows) +
            '<h2>新增管理員</h2><div class="card">' + V.form(ctx, "/admin/admins",
            V.field("姓名", "name") + V.field("帳號", "username") +
            '<label>權限<select name="role"><option value="normal">一般管理員（只管自己的任務）</option>'
            '<option value="super">總管理員（全部權限）</option></select></label>' +
            PASSWORD_FIELDS + "<button>新增</button>", cls="") + "</div>")
    return V.page(ctx, "管理員帳號", body)


@route("POST", "/admin/admins", "super")
def admin_new(ctx):
    create_admin(ctx, "super" if ctx.get("role") == "super" else "normal")
    ctx.flash("管理員已新增。")
    raise Redirect("/admin/admins")


@route("POST", r"/admin/admins/(\d+)/toggle", "super")
def admin_toggle(ctx, aid):
    a = DB.get("admins", aid)
    if not a or a["id"] == ctx.user["id"]:
        raise NotFound()
    DB.update("admins", aid, active="0" if a["active"] == "1" else "1")
    logic.log(DB, ctx.user["name"], "停用管理員" if a["active"] == "1" else "啟用管理員", a["username"])
    raise Redirect("/admin/admins")


@route("GET", "/admin/password", "admin")
def password_page(ctx):
    body = '<div class="card">' + V.form(ctx, "/admin/password",
           V.field("目前密碼", "old", type="password") + PASSWORD_FIELDS +
           "<button>更新密碼</button>", cls="") + "</div>"
    return V.page(ctx, "修改密碼", body)


@route("POST", "/admin/password", "admin")
def password_save(ctx):
    if not logic.check_password(ctx.data.get("old", ""), ctx.user["password"]):
        raise RuleError("目前密碼不正確。")
    a = DB.update("admins", ctx.user["id"], password=new_password(ctx))
    ctx.flash("密碼已更新。")
    ctx.login("admin", a)
    raise Redirect("/admin")


@route("GET", "/admin/settings", "super")
def settings_page(ctx):
    cfg = logic.settings(DB)
    checked = " selected" if cfg["noshow_counts"] == "1" else ""
    body = '<div class="card">' + V.form(ctx, "/admin/settings",
           V.field("開始前幾小時內取消，算臨時取消", "late_hours", cfg["late_hours"], "number",
                   'required min="1" max="720"') +
           V.field("臨時取消幾次列入黑名單", "strike_limit", cfg["strike_limit"], "number",
                   'required min="1" max="99"') +
           '<label>缺席（沒取消也沒到）是否計次<select name="noshow_counts">'
           f'<option value="0">不計</option><option value="1"{checked}>計次</option></select></label>'
           "<button>儲存</button>", cls="") + "</div>"
    body += "<h2>下載 CSV（密碼欄位不包含在內）</h2><div class='card'>" + " ".join(
        f'<a class="btn alt" href="/admin/export/{n}">{label}</a>'
        for n, label in (("volunteers", "志工"), ("tasks", "任務"), ("signups", "認領紀錄"),
                         ("log", "操作紀錄"))) + "</div>"
    return V.page(ctx, "設定與匯出", body)


@route("POST", "/admin/settings", "super")
def settings_save(ctx):
    rows = []
    for key, high in (("late_hours", 720), ("strike_limit", 99)):
        value = ctx.get(key)
        if not (re.fullmatch(r"[0-9]{1,3}", value) and 1 <= int(value) <= high):
            raise RuleError("請輸入合理的數字。")
        rows.append({"key": key, "value": str(int(value))})
    rows.append({"key": "noshow_counts", "value": "1" if ctx.get("noshow_counts") == "1" else "0"})
    DB.save("settings", rows)
    logic.log(DB, ctx.user["name"], "修改設定", "、".join(f"{r['key']}={r['value']}" for r in rows))
    ctx.flash("設定已儲存。")
    raise Redirect("/admin/settings")


@route("GET", r"/admin/export/(volunteers|tasks|signups|log)", "super")
def export(ctx, name):
    import csv
    import io
    from store import _enc
    cols = [c for c in TABLES[name] if c != "password"]
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(cols)
    for r in DB.load(name):
        w.writerow([_enc(r[c]) for c in cols])
    return ("csv", name + ".csv", out.getvalue().encode("utf-8-sig"))


@route("GET", "/admin/log", "admin")
def log_page(ctx):
    rows = [[V.e(r["time"]), V.e(r["actor"]), V.e(r["action"]), V.e(r["detail"])]
            for r in reversed(DB.load("log"))
            # 一般管理員看不到帶有志工手機的註冊、黑名單紀錄
            if ctx.user["role"] == "super" or r["actor"] == ctx.user["name"]][:200]
    return V.page(ctx, "操作紀錄（最近 200 筆）", V.table(["時間", "操作者", "動作", "內容"], rows))


# ───────────────────────── 伺服器 ─────────────────────────

class Handler(BaseHTTPRequestHandler):
    timeout = 30

    def do_GET(self):
        self.handle_request("GET", {})

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if not 0 <= length <= 20_000:
            return self.send(413, b"Request too large")
        raw = self.rfile.read(length).decode("utf-8", "replace")
        self.handle_request("POST", {k: v[0] for k, v in parse_qs(raw).items()})

    def handle_request(self, method, data):
        with LOCK:
            status, body, headers = self.dispatch(method, data)
        self.send(status, body, headers)

    def dispatch(self, method, data):
        path = urlsplit(self.path).path
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except Exception:
            pass
        sid = cookie["sid"].value if "sid" in cookie else ""
        session = SESSIONS.get(sid)
        if not session or (session.get("kind") and session["until"] < time.time()):
            for k in [k for k, s in SESSIONS.items() if s.get("until", 0) < time.time()]:
                del SESSIONS[k]
            sid = secrets.token_urlsafe(32)
            session = SESSIONS[sid] = {"csrf": secrets.token_urlsafe(16),
                                       "until": time.time() + SESSION_SECONDS}
        headers, ctx = {}, None
        try:
            ctx = Ctx(session, data)
            for m, pattern, who, fn in ROUTES:
                match = pattern.match(path)
                if m != method or not match:
                    continue
                if method == "POST" and not secrets.compare_digest(
                        data.get("csrf", "").encode(), ctx.csrf.encode()):
                    ctx.flash("頁面已過期，請再操作一次。", "bad")
                    raise Redirect(self.back(path))
                if who == "volunteer" and ctx.kind != "volunteer":
                    raise Redirect("/admin" if ctx.kind == "admin" else "/login")
                if who in ("admin", "super") and ctx.kind != "admin":
                    raise Redirect("/admin/login")
                if who == "super" and ctx.user["role"] != "super":
                    raise NotFound()
                if method == "GET":
                    ctx.flashes = session.pop("flash", [])
                result = fn(ctx, *match.groups())
                if isinstance(result, tuple):
                    _, filename, body = result
                    headers["Content-Type"] = "text/csv; charset=utf-8"
                    headers["Content-Disposition"] = f'attachment; filename="{filename}"'
                    status = 200
                else:
                    status, body = 200, result.encode()
                break
            else:
                raise NotFound()
        except Redirect as r:
            status, body, headers = 303, b"", {"Location": r.to}
        except RuleError as err:
            ctx.flash(str(err), "bad")
            status, body, headers = 303, b"", {"Location": self.back(path)}
        except NotFound:
            status, body = 404, "找不到頁面，或您沒有權限。".encode()
        except PermissionError:
            traceback.print_exc()
            status, body = 500, "無法寫入資料檔。請確認 CSV 沒有被 Excel 開啟中。".encode()
        except Exception:
            traceback.print_exc()
            status, body = 500, "系統發生錯誤。".encode()
        new_sid = ctx.new_sid if ctx else None
        if new_sid:
            SESSIONS.pop(sid, None)
            sid = new_sid
        headers["Set-Cookie"] = (f"sid={sid}; Path=/; HttpOnly; SameSite=Lax"
                                 + ("; Secure" if SECURE_COOKIE else ""))
        return status, body, headers

    def back(self, path):
        """操作失敗時回到原本的頁面。"""
        ref = urlsplit(self.headers.get("Referer", "")).path
        if re.fullmatch(r"/[A-Za-z0-9/_]*", ref) and not ref.startswith("//"):
            return ref
        return "/admin" if path.startswith("/admin") else "/"

    def send(self, status, body, headers=None):
        self.send_response(status)
        headers = {"Content-Type": "text/html; charset=utf-8", **(headers or {}),
                   "Content-Length": str(len(body)), "Cache-Control": "no-store",
                   "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
                   "Referrer-Policy": "same-origin"}
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)


def main():
    global DB, SECURE_COOKIE
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description="志工登錄系統")
    ap.add_argument("--host", default="127.0.0.1", help="要讓同一網路的手機連線請用 0.0.0.0")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--data", default=os.path.join(here, "data"), help="CSV 資料夾")
    ap.add_argument("--https", action="store_true", help="放在 HTTPS 後面時加上")
    args = ap.parse_args()
    DB = Store(args.data)
    SECURE_COOKIE = args.https
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"志工端   http://127.0.0.1:{args.port}/")
    print(f"管理員端 http://127.0.0.1:{args.port}/admin")
    if not DB.load("admins"):
        print(f"首次設定 http://127.0.0.1:{args.port}/setup   設定碼：{SETUP_CODE}")
    print("按 Ctrl+C 停止", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()

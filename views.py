"""HTML 版面元件。所有使用者輸入的文字都要經過 e()。"""
from html import escape

import logic

CSS = """
:root{--bg:#f6f7f4;--card:#fff;--ink:#1f2a24;--mute:#6b766f;--line:#e2e6df;--main:#1f6f50;--warn:#a15c00;--bad:#b3261e}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.6 system-ui,"Noto Sans TC","PingFang TC","Microsoft JhengHei",sans-serif}
header{background:var(--main);color:#fff;padding:10px 16px}
header .in{max-width:960px;margin:auto;display:flex;flex-wrap:wrap;gap:4px 16px;align-items:center}
header b{margin-right:auto}
header a,header button{color:#fff;background:none;border:0;padding:4px 0;font:inherit;text-decoration:none;cursor:pointer}
header a:hover,header button:hover{text-decoration:underline}
main{max-width:960px;margin:auto;padding:16px}
h1{font-size:1.4rem;margin:8px 0 16px}h2{font-size:1.1rem;margin:24px 0 8px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px;margin-bottom:12px}
.row{display:flex;flex-wrap:wrap;gap:12px;align-items:center;justify-content:space-between}
.mute{color:var(--mute);font-size:.9rem}
.tag{display:inline-block;white-space:nowrap;border-radius:99px;padding:0 10px;font-size:.82rem;background:#e7efe9;color:var(--main)}
.tag.warn{background:#fdf0dc;color:var(--warn)}.tag.bad{background:#fbe5e3;color:var(--bad)}
.msg{border-radius:8px;padding:10px 14px;margin-bottom:12px;background:#e7efe9}
.msg.bad{background:#fbe5e3;color:var(--bad)}
label{display:block;margin-bottom:10px;font-size:.92rem}
input,textarea,select{width:100%;padding:9px 10px;border:1px solid var(--line);border-radius:8px;font:inherit;background:#fff}
button,.btn{background:var(--main);color:#fff;border:1px solid var(--main);border-radius:8px;padding:7px 16px;font:inherit;white-space:nowrap;cursor:pointer;text-decoration:none;display:inline-block}
button.alt,.btn.alt{background:#fff;color:var(--main)}
button.danger{background:#fff;color:var(--bad);border-color:var(--bad)}
button:disabled{opacity:.45;cursor:default}
form.inline{display:inline}
.tablewrap{overflow-x:auto;background:var(--card);border:1px solid var(--line);border-radius:12px}
table{border-collapse:collapse;width:100%;font-size:.93rem}
th,td{text-align:left;padding:9px 12px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--mute);font-weight:600;white-space:nowrap}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:12px;margin-bottom:12px}
.stats .card{margin:0}.stats b{font-size:1.6rem;display:block}
"""

STATUS = {"claimed": ("已認領", ""), "attended": ("已完成", ""),
          "absent": ("缺席", "bad"), "cancelled": ("已取消", "warn")}


def e(value):
    return escape(str(value), quote=True)


def when(task):
    start, end = logic.parse(task["start"]), logic.parse(task["end"])
    week = "一二三四五六日"[start.weekday()]
    tail = end.strftime("%H:%M") if start.date() == end.date() else end.strftime("%m/%d %H:%M")
    return f"{start:%Y/%m/%d}（{week}）{start:%H:%M}–{tail}"


def status_tag(signup):
    text, cls = STATUS[signup["status"]]
    if signup["late_cancel"] == "1":
        text, cls = "臨時取消", "bad"
    return f'<span class="tag {cls}">{text}</span>'


def form(ctx, action, inner, confirm="", cls="inline"):
    ask = f' onsubmit="return confirm(this.dataset.ask)" data-ask="{e(confirm)}"' if confirm else ""
    return (f'<form method="post" action="{e(action)}" class="{cls}"{ask}>'
            f'<input type="hidden" name="csrf" value="{e(ctx.csrf)}">{inner}</form>')


def field(label, name, value="", type="text", extra="required"):
    return f'<label>{label}<input name="{name}" type="{type}" value="{e(value)}" {extra}></label>'


def table(headers, rows, empty="目前沒有資料"):
    if not rows:
        return f'<div class="card mute">{empty}</div>'
    head = "".join(f"<th>{h}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return f'<div class="tablewrap"><table><tr>{head}</tr>{body}</table></div>'


def page(ctx, title, body):
    nav = ""
    if ctx.kind == "volunteer":
        nav = '<a href="/">找任務</a><a href="/me">我的紀錄</a>'
    elif ctx.kind == "admin":
        nav = ('<a href="/admin">任務</a><a href="/admin/volunteers">志工</a>'
               '<a href="/admin/log">操作紀錄</a>')
        if ctx.user["role"] == "super":
            nav += '<a href="/admin/admins">管理員</a><a href="/admin/settings">設定</a>'
        nav += '<a href="/admin/password">改密碼</a>'
    if ctx.user:
        nav += form(ctx, "/logout", "<button>登出</button>")
    flashes = "".join(f'<div class="msg {kind}">{e(text)}</div>' for kind, text in ctx.flashes)
    brand = "志工管理後台" if ctx.kind == "admin" else "志工任務平台"
    return ('<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            f"<title>{e(title)}｜{brand}</title><style>{CSS}</style></head><body>"
            f'<header><div class="in"><b>{brand}</b>{nav}</div></header>'
            f"<main>{flashes}<h1>{e(title)}</h1>{body}</main></body></html>")

"""規則：認領、取消、臨時取消計次、黑名單、出席紀錄。"""
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

from store import LOCK

TZ = timezone(timedelta(hours=8))  # 台灣時間
FMT = "%Y-%m-%d %H:%M:%S"

DEFAULT_SETTINGS = {
    "late_hours": "24",      # 開始前幾小時內取消算「臨時取消」
    "strike_limit": "3",     # 臨時取消幾次進黑名單
    "noshow_counts": "0",    # 缺席是否也計次 (1=是)
}


class RuleError(Exception):
    """顯示給使用者看的錯誤訊息。"""


def now():
    return datetime.now(TZ).replace(tzinfo=None)


def stamp():
    return now().strftime(FMT)


def parse(s):
    for fmt in (FMT, "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            pass
    raise RuleError("時間格式不正確")


def hash_password(pw):
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), 200_000).hex()
    return f"{salt}${digest}"


def check_password(pw, stored):
    salt, _, digest = stored.partition("$")
    test = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), 200_000).hex()
    return hmac.compare_digest(test, digest)


def settings(db):
    out = dict(DEFAULT_SETTINGS)
    out.update({r["key"]: r["value"] for r in db.load("settings")})
    return out


def log(db, actor, action, detail=""):
    db.insert("log", {"time": stamp(), "actor": actor, "action": action, "detail": detail})


def strikes(db, volunteer, signups=None):
    """目前累計次數。管理員解除黑名單後，之前的紀錄保留但不再計算。"""
    signups = db.load("signups") if signups is None else signups
    count_noshow = settings(db)["noshow_counts"] == "1"
    since = volunteer["strikes_reset_at"]
    n = 0
    for s in signups:
        if s["volunteer_id"] != volunteer["id"]:
            continue
        if s["late_cancel"] == "1" and s["cancelled_at"] > since:
            n += 1
        elif count_noshow and s["status"] == "absent" and s["marked_at"] > since:
            n += 1
    return n


def refresh_blacklist(db, volunteer_id):
    """達到上限就列入黑名單。只會加入，解除一律由總管理員手動。"""
    v = db.get("volunteers", volunteer_id)
    if v["blacklisted"] != "1" and strikes(db, v) >= int(settings(db)["strike_limit"]):
        db.update("volunteers", v["id"], blacklisted="1")
        log(db, "系統", "列入黑名單", f"{v['name']}（{v['phone']}）")
        return True
    return False


def filled(task_id, signups):
    return sum(1 for s in signups
               if s["task_id"] == task_id and s["status"] in ("claimed", "attended", "absent"))


def is_late(db, task):
    return parse(task["start"]) - now() < timedelta(hours=int(settings(db)["late_hours"]))


def claim(db, volunteer_id, task_id):
    with LOCK:
        v = db.get("volunteers", volunteer_id)
        task = db.get("tasks", task_id)
        if v["blacklisted"] == "1":
            raise RuleError("您目前在黑名單中，無法認領任務，請聯絡管理員。")
        if not task or task["status"] != "open":
            raise RuleError("這個任務已不開放。")
        if parse(task["start"]) <= now():
            raise RuleError("任務已經開始，無法認領。")
        signups = db.load("signups")
        mine = [s for s in signups if s["volunteer_id"] == v["id"] and s["status"] == "claimed"]
        if any(s["task_id"] == task["id"] for s in mine):
            raise RuleError("您已經認領過這個任務。")
        if filled(task["id"], signups) >= int(task["capacity"]):
            raise RuleError("名額已滿。")
        tasks = {t["id"]: t for t in db.load("tasks")}
        for s in mine:
            other = tasks[s["task_id"]]
            if parse(task["start"]) < parse(other["end"]) and parse(other["start"]) < parse(task["end"]):
                raise RuleError(f"時間和您已認領的「{other['title']}」重疊。")
        db.insert("signups", {"task_id": task["id"], "volunteer_id": v["id"],
                              "status": "claimed", "claimed_at": stamp(), "late_cancel": "0"})
        log(db, v["name"], "認領任務", task["title"])


def cancel(db, volunteer_id, signup_id):
    """回傳 (是否臨時取消, 是否因此進黑名單)。"""
    with LOCK:
        s = db.get("signups", signup_id)
        if not s or s["volunteer_id"] != str(volunteer_id) or s["status"] != "claimed":
            raise RuleError("找不到可取消的紀錄。")
        task = db.get("tasks", s["task_id"])
        if parse(task["start"]) <= now():
            raise RuleError("任務已經開始，無法取消，請聯絡管理員。")
        late = is_late(db, task)
        db.update("signups", s["id"], status="cancelled", cancelled_at=stamp(),
                  late_cancel="1" if late else "0")
        v = db.get("volunteers", volunteer_id)
        log(db, v["name"], "臨時取消" if late else "取消認領", task["title"])
        return late, refresh_blacklist(db, v["id"]) if late else False


def mark(db, admin, signup_id, result):
    """管理員點名。result: attended / absent / claimed(還原)"""
    with LOCK:
        s = db.get("signups", signup_id)
        if not s or s["status"] == "cancelled" or result not in ("attended", "absent", "claimed"):
            raise RuleError("無法更新這筆紀錄。")
        task = db.get("tasks", s["task_id"])
        if result != "claimed" and parse(task["start"]) > now():
            raise RuleError("任務開始後才能點名。")
        db.update("signups", s["id"], status=result, marked_by=admin["name"], marked_at=stamp())
        v = db.get("volunteers", s["volunteer_id"])
        label = {"attended": "出席", "absent": "缺席", "claimed": "還原未點名"}[result]
        log(db, admin["name"], f"點名：{label}", f"{v['name']}／{task['title']}")
        refresh_blacklist(db, v["id"])


def cancel_task(db, admin, task_id):
    """管理員取消任務：已認領的志工一併取消，不計次。"""
    with LOCK:
        task = db.update("tasks", task_id, status="cancelled")
        signups = db.load("signups")
        for s in signups:
            if s["task_id"] == task["id"] and s["status"] == "claimed":
                s.update(status="cancelled", cancelled_at=stamp(), late_cancel="0",
                         marked_by=admin["name"])
        db.save("signups", signups)
        log(db, admin["name"], "取消任務", task["title"])


def hours(task):
    return (parse(task["end"]) - parse(task["start"])).total_seconds() / 3600

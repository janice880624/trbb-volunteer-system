"""CSV 資料庫。每張表一個檔案，寫入時先寫暫存檔再整檔替換，避免寫到一半壞掉。"""
import csv
import os
import threading

TABLES = {
    "volunteers": ["id", "phone", "name", "password", "created_at",
                   "blacklisted", "strikes_reset_at", "note", "active"],
    "admins": ["id", "username", "name", "password", "role", "active", "created_at"],
    "tasks": ["id", "title", "description", "location", "start", "end",
              "capacity", "owner_admin_id", "status", "created_at"],
    "signups": ["id", "task_id", "volunteer_id", "status", "claimed_at",
                "cancelled_at", "late_cancel", "marked_by", "marked_at"],
    "settings": ["key", "value"],
    "log": ["id", "time", "actor", "action", "detail"],
}

# 整個系統只用一把鎖：檢查名額與寫入必須是同一個動作，才不會超收。
LOCK = threading.RLock()

# Excel 會把這些開頭的儲存格當公式執行
_RISKY = ("=", "+", "-", "@", "\t", "\r", "'")


def _enc(value):
    s = "" if value is None else str(value)
    return "'" + s if s.startswith(_RISKY) else s


def _dec(s):
    s = s or ""
    return s[1:] if s.startswith("'") and s[1:].startswith(_RISKY) else s


class Store:
    def __init__(self, folder):
        self.folder = folder
        os.makedirs(folder, exist_ok=True)
        for name in TABLES:
            if not os.path.exists(self.path(name)):
                self.save(name, [])

    def path(self, name):
        return os.path.join(self.folder, name + ".csv")

    def load(self, name):
        with LOCK, open(self.path(name), newline="", encoding="utf-8-sig") as f:
            return [{k: _dec(row.get(k)) for k in TABLES[name]}
                    for row in csv.DictReader(f)]

    def save(self, name, rows):
        with LOCK:
            tmp = self.path(name) + ".tmp"
            # utf-8-sig 讓 Excel 直接開啟時中文不會變亂碼
            with open(tmp, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.DictWriter(f, fieldnames=TABLES[name])
                w.writeheader()
                for row in rows:
                    w.writerow({k: _enc(row.get(k)) for k in TABLES[name]})
            os.replace(tmp, self.path(name))

    def next_id(self, rows):
        return str(max((int(r["id"]) for r in rows if r["id"].isdigit()), default=0) + 1)

    def insert(self, name, row):
        with LOCK:
            rows = self.load(name)
            row = dict(row, id=self.next_id(rows))
            rows.append(row)
            self.save(name, rows)
            return row

    def get(self, name, row_id):
        return next((r for r in self.load(name) if r["id"] == str(row_id)), None)

    def update(self, name, row_id, **changes):
        with LOCK:
            rows = self.load(name)
            for r in rows:
                if r["id"] == str(row_id):
                    r.update(changes)
                    self.save(name, rows)
                    return r
            return None

"""Gom cảnh báo: đọc kết quả AI theo seq, chép sự kiện, gắn vào cảnh báo (hợp đồng AI mục 2.3, 5; kiến trúc mục 1, ⑥).

Một lượt gom của một công ty là một giao dịch: khoá dòng công ty → đọc mọi phiên bản sự kiện của các lần chạy
SUCCEEDED/PARTIAL có seq > companies.ai_read_seq → áp theo thứ tự seq → thông báo → lưu mốc. Lỗi giữa chừng thì
không gì được ghi, lần sau đọc lại từ mốc cũ.

Bốn quy tắc (chỉ sự kiện kind = LEAK vào cảnh báo):
  1. Sự kiện đã có: cập nhật số liệu của lần đó.
  2. Sự kiện mới, vùng đang có cảnh báo mở: gắn thành "Lần N".
  3. Sự kiện mới, vùng không có cảnh báo mở: mở cảnh báo mới, "Lần 1".
  4. Cảnh báo đã đóng không mở lại; sự kiện sau đó mở cảnh báo mới.
Đọc bù nhiều phiên bản một lượt: sự kiện chưa từng vào cảnh báo mà phiên bản cuối của lượt là đã rút lại hoặc không
còn là nghi rò rỉ thì chỉ chép, không mở cảnh báo, không thành "Lần N". Phiên bản cuối là ENDED thì vẫn mở.
Rẽ nhánh theo kind, status, change_reason; không theo detected_by.

Thông báo: tính một lần cho mỗi cảnh báo, sau khi áp hết các phiên bản của lượt gom, theo trạng thái cuối so với
trạng thái đầu lượt. Đọc bù nhiều lần chạy cũ (lần đọc đầu, hay AI báo hụt) không sinh thông báo cho từng phiên bản.

Gom không đổi trạng thái xử lý, ưu tiên, đội, hạn; không đóng cảnh báo; không xoá gì.
"""

import logging
from dataclasses import dataclass, field
from uuid import UUID

import psycopg

from app.db.pool import transaction
from app.schemas.common import alert_no
from app.services.history import add_history
from app.services.notify import notification_text, notify, publish_alert_changed

log = logging.getLogger("gom")

LIVE = ("ONGOING", "CLOSE_SUGGESTED")

# Các cột chép nguyên từ ai.event_version sang app.events.
_COPY = (
    "version", "run_id", "changed_at", "change_reason", "dma_id", "meter_codes", "kind", "stream", "status",
    "started_at_est", "detected_at", "close_suggested_at", "ended_at", "retracted_at", "excess_m3h", "lost_m3",
    "trend", "urgent", "severity_reasons", "confidence", "confidence_reasons", "detected_by", "op_log_overlap",
    "note", "data_basis",
)

# NO KEY UPDATE: hai lượt gom của một công ty nối đuôi nhau, nhưng không chặn việc ghi lịch sử, thông báo
# (khoá ngoại tới companies) của người dùng đang giữ khoá cảnh báo, nên không khoá chéo.
_LOCK_COMPANY = "SELECT ai_read_seq, alert_prefix FROM app.companies WHERE company_id = %s FOR NO KEY UPDATE"

_TARGET = """
SELECT max(seq) AS seq FROM ai.run
WHERE company_id = %s AND seq > %s AND status IN ('SUCCEEDED', 'PARTIAL')
"""

_VERSIONS = f"""
SELECT v.event_code, {", ".join(f"v.{c}" for c in _COPY)}
FROM ai.run r JOIN ai.event_version v ON v.run_id = r.run_id AND v.company_id = r.company_id
WHERE r.company_id = %s AND r.seq > %s AND r.seq <= %s AND r.status IN ('SUCCEEDED', 'PARTIAL')
ORDER BY r.seq, v.changed_at, v.event_code, v.version
"""

_UPSERT_EVENT = f"""
INSERT INTO app.events (company_id, event_code, {", ".join(_COPY)})
VALUES (%(company_id)s, %(event_code)s, {", ".join(f"%({c})s" for c in _COPY)})
ON CONFLICT (company_id, event_code) DO UPDATE
SET {", ".join(f"{c} = EXCLUDED.{c}" for c in _COPY)}, copied_at = now()
"""


@dataclass
class _Touched:
    """Một cảnh báo bị chạm tới trong lượt gom."""

    created: bool
    before: dict  # nhãn đầu lượt (cảnh báo mới: mọi nhãn false)
    was_retracted: dict[str, bool] = field(default_factory=dict)  # mã sự kiện → đã rút lại lúc đầu lượt
    new_events: set[str] = field(default_factory=set)
    resumed: set[str] = field(default_factory=set)
    not_reduced: bool = False


_NO_FLAGS = {"flag_close_suggested": False, "flag_urgent": False, "flag_not_reduced": False}


class _Batch:
    def __init__(self, conn: psycopg.Connection, company_id: UUID, prefix: str, gone: set[str]) -> None:
        self.conn = conn
        self.gone = gone  # sự kiện mà cuối lượt đã rút lại hoặc không còn là nghi rò rỉ
        self.cid = company_id
        self.prefix = prefix
        self.touched: dict[UUID, _Touched] = {}

    # ------------------------------------------------------------ đọc, khoá

    def _event(self, code: str) -> dict | None:
        return self.conn.execute(
            "SELECT event_code, version, kind, status, alert_id, seq_no FROM app.events "
            "WHERE company_id = %s AND event_code = %s",
            (self.cid, code),
        ).fetchone()

    def _open_alert(self, *, alert_id: UUID | None = None, dma_id: UUID | None = None) -> dict | None:
        """Cảnh báo còn mở theo mã hoặc theo vùng; khoá dòng tới hết giao dịch."""
        a = self.conn.execute(
            """SELECT * FROM app.alerts
               WHERE company_id = %(c)s AND state <> 'closed'
                 AND (%(a)s::uuid IS NULL OR alert_id = %(a)s::uuid) AND (%(d)s::uuid IS NULL OR dma_id = %(d)s::uuid)
               FOR NO KEY UPDATE""",
            {"c": self.cid, "a": alert_id, "d": dma_id},
        ).fetchone()
        if a and a["alert_id"] not in self.touched:
            self.touched[a["alert_id"]] = _Touched(created=False, before={k: a[k] for k in _NO_FLAGS})
        return a

    def _history(self, alert_id: UUID, v: dict, action: str, text: str) -> None:
        # Giờ của dòng lịch sử là lúc AI đổi sự kiện; đọc bù sau vẫn đúng thứ tự thời gian.
        add_history(self.conn, company_id=self.cid, entity_type="alert", entity_id=alert_id, action=action, text=text,
                    data={"event_code": v["event_code"], "version": v["version"]}, at=v["changed_at"])

    # ------------------------------------------------------------ áp một phiên bản

    def apply(self, v: dict) -> bool:
        e = self._event(v["event_code"])
        if e and v["version"] <= e["version"]:
            return False  # đã áp
        self.conn.execute(_UPSERT_EVENT, {**v, "company_id": self.cid})
        a = self._open_alert(alert_id=e["alert_id"]) if e and e["alert_id"] else None
        if a and e:
            self.touched[a["alert_id"]].was_retracted.setdefault(v["event_code"], e["status"] == "RETRACTED")

        entering = v["kind"] == "LEAK" and v["status"] in LIVE and (
            e is None
            or e["alert_id"] is None
            or e["kind"] != "LEAK"
            or e["status"] == "RETRACTED"
            or v["change_reason"] in ("TYPE_TO_LEAK", "UNRETRACTED")
        )
        if entering and (e is None or e["alert_id"] is None) and v["event_code"] in self.gone:
            entering = False
        if entering:
            a = self._enter(v, e, a)
        elif a and e:
            self._update(v, e, a)
        if a:
            self._recompute(a, v)
        return True

    def _enter(self, v: dict, e: dict | None, a: dict | None) -> dict | None:
        """Sự kiện nghi rò rỉ vào cảnh báo. Trả cảnh báo đang chứa nó (None: vùng lạ)."""
        code = v["event_code"]
        back = e is not None and e["alert_id"] is not None  # từng là một lần của cảnh báo nào đó
        if a and e:  # vẫn là lần cũ của cảnh báo đang mở
            self.touched[a["alert_id"]].resumed.add(code)
            self._history(a["alert_id"], v, "event_resumed", f"Nghi rò rỉ trở lại (lần {e['seq_no']})")
            return a

        a = self._open_alert(dma_id=v["dma_id"])
        if a is None:
            a = self._create(v)
            if a is None:
                return None
        n = self.conn.execute(
            "SELECT coalesce(max(seq_no), 0) + 1 AS n FROM app.events WHERE alert_id = %s", (a["alert_id"],)
        ).fetchone()["n"]
        self.conn.execute(
            "UPDATE app.events SET alert_id = %s, seq_no = %s WHERE company_id = %s AND event_code = %s",
            (a["alert_id"], n, self.cid, code),
        )
        t = self.touched[a["alert_id"]]
        (t.resumed if back else t.new_events).add(code)
        if back:  # app.events chỉ giữ một cảnh báo cho mỗi sự kiện: cảnh báo đã đóng còn dấu ở lịch sử
            self.conn.execute(
                """UPDATE app.alerts SET event_count = (SELECT count(*) FROM app.events e WHERE e.alert_id = %(a)s)
                   WHERE alert_id = %(a)s""",
                {"a": e["alert_id"]},
            )
            self._history(e["alert_id"], v, "event_moved",
                          f"Lần {e['seq_no']} chuyển sang {alert_no(self.prefix, a['alert_no'])}")
        if t.created and n == 1:
            self._history(a["alert_id"], v, "opened", "Mở cảnh báo, lần 1")
        else:
            self.conn.execute(
                "UPDATE app.alerts SET flag_new_event = true WHERE alert_id = %s AND NOT flag_new_event",
                (a["alert_id"],),
            )
            self._history(a["alert_id"], v, "event_attached",
                          f"Nghi rò rỉ trở lại (lần {n})" if back else f"Nghi rò rỉ lần {n}")
        return a

    def _create(self, v: dict) -> dict | None:
        dma = self.conn.execute(
            "SELECT name FROM app.dmas WHERE company_id = %s AND dma_id = %s", (self.cid, v["dma_id"])
        ).fetchone()
        if dma is None:
            log.warning("Sự kiện %s thuộc vùng không có trong app (%s): không mở cảnh báo", v["event_code"], v["dma_id"])
            return None
        no = self.conn.execute(
            "UPDATE app.companies SET alert_seq = alert_seq + 1 WHERE company_id = %s RETURNING alert_seq", (self.cid,)
        ).fetchone()["alert_seq"]
        a = self.conn.execute(
            """INSERT INTO app.alerts (company_id, alert_no, dma_id, dma_name, alerted_at)
               VALUES (%s, %s, %s, %s, %s) RETURNING *""",
            (self.cid, no, v["dma_id"], dma["name"],
             v["detected_at"] if v["change_reason"] == "NEW" else v["changed_at"]),
        ).fetchone()
        self.touched[a["alert_id"]] = _Touched(created=True, before=dict(_NO_FLAGS))
        return a

    def _update(self, v: dict, e: dict, a: dict) -> None:
        """Phiên bản mới của một lần đang nằm trong cảnh báo mở."""
        aid, n, reason = a["alert_id"], e["seq_no"], v["change_reason"]
        not_reduced = reason == "NOT_REDUCED_AFTER_REPAIR" or (
            reason == "RESUMED"
            and self.conn.execute(
                "SELECT 1 FROM app.field_reports WHERE alert_id = %s AND result = 'fixed' LIMIT 1", (aid,)
            ).fetchone() is not None
        )
        if not_reduced:
            self.touched[aid].not_reduced = True
            self.conn.execute("UPDATE app.alerts SET flag_not_reduced = true WHERE alert_id = %s", (aid,))
            self._history(aid, v, "not_reduced", "Chưa giảm sau sửa")
        elif reason == "RESUMED":
            self._history(aid, v, "event_resumed", f"Nghi rò rỉ trở lại (lần {n})")
        if v["status"] == "RETRACTED" and e["status"] != "RETRACTED":
            self._history(aid, v, "event_retracted", f"Lần {n} đã rút lại")
        elif v["status"] == "ENDED" and e["status"] != "ENDED":
            self._history(aid, v, "event_ended", f"Lần {n} đã kết thúc")
        elif v["kind"] != "LEAK" and e["kind"] == "LEAK":
            what = "đã rõ nguyên nhân" if v["kind"] == "EXPLAINED" else "là lỗi số đo"
            self._history(aid, v, "event_retyped", f"Lần {n} {what}")

    def _recompute(self, a: dict, v: dict) -> None:
        """Tính lại số liệu và nhãn của cảnh báo mở từ các lần của nó.

        - Bắt đầu nghi rò rỉ, lưu lượng dư: của lần nghi rò rỉ mới nhất chưa rút lại (không còn lần nào thì lần mới nhất).
        - Đề xuất đóng: không còn lần nghi rò rỉ nào ONGOING. Có nhãn này thì bỏ nhãn Chưa giảm sau sửa.
        - Khẩn cấp: có lần nghi rò rỉ chưa kết thúc mang urgent.
        """
        aid = a["alert_id"]
        old = self.conn.execute(
            "SELECT flag_close_suggested, flag_urgent FROM app.alerts WHERE alert_id = %s", (aid,)
        ).fetchone()
        evs = self.conn.execute(
            """SELECT kind, status, urgent, started_at_est, excess_m3h FROM app.events
               WHERE alert_id = %s ORDER BY seq_no DESC""",
            (aid,),
        ).fetchall()
        leak = [x for x in evs if x["kind"] == "LEAK" and x["status"] != "RETRACTED"]
        last = (leak or evs)[0]
        close = not any(x["status"] == "ONGOING" for x in leak)
        urgent = any(x["urgent"] and x["status"] in LIVE for x in leak)
        self.conn.execute(
            """UPDATE app.alerts a SET event_count = %(n)s, leak_started_at = %(at)s, latest_excess_m3h = %(ex)s,
                      flag_close_suggested = %(cs)s, flag_urgent = %(ur)s,
                      flag_not_reduced = flag_not_reduced AND NOT %(cs)s
               WHERE a.alert_id = %(a)s
                 AND (a.event_count, a.leak_started_at, a.latest_excess_m3h, a.flag_close_suggested, a.flag_urgent,
                      a.flag_not_reduced)
                     IS DISTINCT FROM (%(n)s, %(at)s::timestamptz, %(ex)s::float8, %(cs)s, %(ur)s,
                                       a.flag_not_reduced AND NOT %(cs)s)""",
            {"a": aid, "n": len(evs), "at": last["started_at_est"], "ex": last["excess_m3h"], "cs": close, "ur": urgent},
        )
        if close and not old["flag_close_suggested"]:
            self._history(aid, v, "close_suggested", "Đề xuất đóng")
        if urgent and not old["flag_urgent"]:
            self._history(aid, v, "urgent", "Khẩn cấp")

    # ------------------------------------------------------------ thông báo, đẩy tin

    def finish(self) -> None:
        """Một lần cho mỗi cảnh báo, theo trạng thái cuối."""
        for aid, t in self.touched.items():
            a = self.conn.execute("SELECT * FROM app.alerts WHERE alert_id = %s", (aid,)).fetchone()
            evs = {x["event_code"]: x for x in self.conn.execute(
                "SELECT event_code, seq_no, kind, status FROM app.events WHERE alert_id = %s", (aid,)).fetchall()}
            no = alert_no(self.prefix, a["alert_no"])
            team = a["team_id"] if a["state"] == "assigned" else None  # đội đang đi làm

            def send(kind: str, n: int | None = None, to_team: bool = False, *, aid=aid, a=a, no=no, team=team) -> None:
                notify(self.conn, company_id=self.cid, kind=kind, text=notification_text(kind, no, a["dma_name"], n=n),
                       alert_id=aid, operators=True, team_id=team if to_team else None)

            def latest_live(codes: set[str], *, evs=evs) -> int | None:
                return max((evs[c]["seq_no"] for c in codes if c in evs and evs[c]["kind"] == "LEAK"
                            and evs[c]["status"] in LIVE), default=None)

            if t.created:
                send("new_alert")
            else:
                n = latest_live(t.new_events)
                if n is not None:
                    send("leak_event_n", n=n, to_team=True)
                elif latest_live(t.resumed) is not None:
                    send("leak_resumed", to_team=True)
                if team:
                    for code, was in sorted(t.was_retracted.items()):
                        if not was and code in evs and evs[code]["status"] == "RETRACTED":
                            send("event_retracted", n=evs[code]["seq_no"])
            if t.not_reduced and a["flag_not_reduced"]:
                send("not_reduced_after_repair")
            if a["flag_urgent"] and not t.before["flag_urgent"]:
                send("urgent", to_team=True)
            if a["flag_close_suggested"] and not t.before["flag_close_suggested"]:
                send("close_suggested")
            publish_alert_changed(self.conn, self.cid, aid)


def gom_company(company_id: UUID) -> int:
    """Đọc phần mới của schema ai, chép sự kiện, gom vào cảnh báo, lưu mốc — một giao dịch.

    Gọi cùng lúc từ nhiều nơi, gọi lại nhiều lần đều an toàn. Trả số phiên bản sự kiện đã áp."""
    with transaction() as conn:
        c = conn.execute(_LOCK_COMPANY, (company_id,)).fetchone()
        if c is None:
            raise ValueError(f"Không có công ty {company_id}")
        mark = c["ai_read_seq"]
        # Chốt đích trước rồi mới đọc phiên bản: lần chạy xong giữa hai câu lệnh để lượt sau.
        target = conn.execute(_TARGET, (company_id, mark)).fetchone()["seq"]
        if target is None:
            return 0
        versions = conn.execute(_VERSIONS, (company_id, mark, target)).fetchall()
        last: dict[str, dict] = {}
        for v in versions:
            if v["event_code"] not in last or v["version"] > last[v["event_code"]]["version"]:
                last[v["event_code"]] = v
        gone = {code for code, v in last.items() if v["kind"] != "LEAK" or v["status"] == "RETRACTED"}
        batch = _Batch(conn, company_id, c["alert_prefix"], gone)
        applied = sum(batch.apply(v) for v in versions)
        batch.finish()
        conn.execute(
            "UPDATE app.companies SET ai_read_seq = %s, ai_read_at = now() WHERE company_id = %s", (target, company_id)
        )
    log.info("Gom %s: seq %s → %s, %s phiên bản, %s cảnh báo", company_id, mark, target, applied, len(batch.touched))
    return applied

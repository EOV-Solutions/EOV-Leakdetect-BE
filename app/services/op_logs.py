"""Đọc nhật ký vận hành (kiểu OpLog của FE), tính `locked`, `overlap_alerts`. Đặc tả: API.md mục 6."""

from uuid import UUID

import psycopg

from app.schemas.common import alert_no

# Khoảng của cảnh báo a: [bắt đầu sớm nhất của các lần, lúc đóng hoặc bây giờ].
ALERT_FROM = ("coalesce((SELECT min(e.started_at_est) FROM app.events e WHERE e.alert_id = a.alert_id), a.alerted_at)")
ALERT_TO = "coalesce(a.closed_at, now())"


def overlaps(start: str, end: str) -> str:
    """Khoảng [start, end] (biểu thức SQL) giao với khoảng của cảnh báo a; chỉ chạm mép thì không tính."""
    return f"({start} < {ALERT_TO} AND {end} > {ALERT_FROM})"


_SQL = f"""
SELECT o.op_log_id, o.op_type, o.start_at, o.end_at, o.meter_codes, o.note, u.full_name AS recorded_by, o.recorded_at,
       o.version, o.cancelled, o.cancel_reason, o.cancelled_at, o.dma_ids, d.dmas, ov.alerts
FROM app.op_logs o
LEFT JOIN app.users u ON u.user_id = o.recorded_by
CROSS JOIN LATERAL (
    SELECT coalesce(jsonb_agg(jsonb_build_object('dma_id', x.dma_id, 'name', x.name) ORDER BY x.name), '[]') AS dmas
    FROM app.dmas x WHERE x.company_id = o.company_id AND x.dma_id = ANY(o.dma_ids)
) d
CROSS JOIN LATERAL (
    SELECT coalesce(jsonb_agg(jsonb_build_object('alert_id', a.alert_id, 'no', a.alert_no, 'prefix', c.alert_prefix,
                                                 'closed', a.state = 'closed') ORDER BY a.alert_no), '[]') AS alerts
    FROM app.alerts a JOIN app.companies c ON c.company_id = a.company_id
    WHERE a.company_id = o.company_id AND a.dma_id = ANY(o.dma_ids) AND {overlaps('o.start_at', 'o.end_at')}
) ov
WHERE o.company_id = %(cid)s
"""


def read_op_logs(conn: psycopg.Connection, company_id: UUID, where: str = "", params: dict | None = None,
                 overlap_alert_id: UUID | None = None) -> list[dict]:
    """OpLog[], start_at mới trước. `where`: điều kiện thêm trên o (bắt đầu bằng AND).
    overlap_alert_id: chỉ nhật ký trùng giờ với cảnh báo đó."""
    sql, args = _SQL + where, {**(params or {}), "cid": company_id}
    if overlap_alert_id:
        sql += " AND ov.alerts @> jsonb_build_array(jsonb_build_object('alert_id', %(ov_alert)s::uuid))"
        args["ov_alert"] = overlap_alert_id
    out = []
    for r in conn.execute(sql + " ORDER BY o.start_at DESC, o.op_log_id", args).fetchall():
        alerts = r.pop("alerts")
        r.pop("dma_ids")
        out.append({
            **r,
            "recorded_by": r["recorded_by"] or "",
            "locked": any(a["closed"] for a in alerts),
            "overlap_alerts": [{"alert_id": a["alert_id"], "alert_no": alert_no(a["prefix"], a["no"])} for a in alerts],
        })
    return out

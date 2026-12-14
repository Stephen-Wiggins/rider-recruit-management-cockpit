from __future__ import annotations

import csv
import hashlib
import io
import json
import uuid
import zipfile
from xml.sax.saxutils import escape

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.db import ExportAuditRow, utc_now_iso
from app.schemas import CockpitOverviewResponse, ExportAuditResponse, ExportFormat


def _col_letter(idx: int) -> str:
    res = ""
    n = idx
    while n > 0:
        n, rem = divmod(n - 1, 26)
        res = chr(65 + rem) + res
    return res


def _build_sheet_xml(rows: list[list[object]], watermark: str) -> str:
    row_xml: list[str] = []
    for r_idx, row in enumerate(rows, start=1):
        cells: list[str] = []
        for c_idx, val in enumerate(row, start=1):
            ref = f"{_col_letter(c_idx)}{r_idx}"
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                cells.append(f'<c r="{ref}"><v>{val}</v></c>')
            else:
                text_val = escape(str(val if val is not None else ""))
                cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{text_val}</t></is></c>')
        row_xml.append(f'<row r="{r_idx}">{"".join(cells)}</row>')
    wm_escaped = escape(watermark)
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"<sheetData>{''.join(row_xml)}</sheetData>"
        f"<headerFooter><oddHeader>&amp;C&amp;8{wm_escaped}</oddHeader>"
        f"<oddFooter>&amp;C&amp;8{wm_escaped}</oddFooter></headerFooter>"
        "</worksheet>"
    )


def _build_ooxml_xlsx(sheets: list[tuple[str, list[list[object]]]], watermark: str) -> bytes:
    """Build a standards-compliant OOXML .xlsx workbook with cell & header/footer watermarks using stdlib only."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        overrides = [
            '<Override PartName="/xl/workbook.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>',
        ]
        sheet_tags = []
        rel_tags = []
        for idx, (sheet_name, rows) in enumerate(sheets, start=1):
            overrides.append(
                f'<Override PartName="/xl/worksheets/sheet{idx}.xml" '
                'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            )
            sheet_tags.append(f'<sheet name="{escape(sheet_name[:31])}" sheetId="{idx}" r:id="rId{idx}"/>')
            rel_tags.append(
                f'<Relationship Id="rId{idx}" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
                f'Target="worksheets/sheet{idx}.xml"/>'
            )
            zf.writestr(f"xl/worksheets/sheet{idx}.xml", _build_sheet_xml(rows, watermark))

        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            f"{''.join(overrides)}"
            "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
            'Target="xl/workbook.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f"<sheets>{''.join(sheet_tags)}</sheets>"
            "</workbook>",
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f"{''.join(rel_tags)}"
            "</Relationships>",
        )
    return buf.getvalue()


def export_cockpit_report(
    session: Session,
    overview: CockpitOverviewResponse,
    fmt: ExportFormat,
    actor: str,
) -> tuple[bytes, str, str, ExportAuditResponse]:
    """Generate watermarked CSV or XLSX aggregate report and persist an export audit log (AC6)."""
    export_id = f"exp_{uuid.uuid4().hex[:10]}"
    now = utc_now_iso()
    watermark = f"WATERMARK | CONFIDENTIAL AGGREGATE ONLY (ZERO-PII) | actor={actor} | at={now} | id={export_id}"

    k = overview.kpis
    kpi_rows: list[list[object]] = [
        [watermark],
        ["Metric", "Value"],
        ["leads_total", k.leads_total],
        ["ai_reception_rate_pct", k.ai_reception_rate],
        ["completion_rate_pct", k.completion_rate],
        ["ai_first_reply_avg_ms", k.ai_first_reply_avg_ms],
        ["ai_first_reply_p95_ms", k.ai_first_reply_p95_ms],
        ["booking_show_rate_pct", k.booking_show_rate],
        ["handoff_rate_pct", k.handoff_rate],
        ["hired_total", k.hired_total],
        ["hired_rate_pct", k.hired_rate],
    ]
    channel_rows: list[list[object]] = [
        [watermark],
        ["channel", "leads", "ai_replied", "completed", "booked", "interviewed", "hired", "completion_rate", "booking_show_rate", "hired_rate"],
        *[
            [c.channel, c.leads, c.ai_replied, c.completed, c.booked, c.interviewed, c.hired, c.completion_rate, c.booking_show_rate, c.hired_rate]
            for c in overview.channels
        ],
    ]
    station_rows: list[list[object]] = [
        [watermark],
        ["station_id", "station_name", "city", "open_quota", "hired_count", "booked_count", "quota_gap", "fill_rate", "urgency"],
        *[
            [s.station_id, s.station_name, s.city, s.open_quota, s.hired_count, s.booked_count, s.quota_gap, s.fill_rate, s.urgency]
            for s in overview.stations_gap
        ],
    ]
    audit_rows: list[list[object]] = [
        [watermark],
        ["export_id", export_id],
        ["actor", actor],
        ["exported_at", now],
        ["filters", json.dumps(overview.filters, ensure_ascii=False)],
        ["total_events_matched", overview.total_events_matched],
        ["qa_sampled_total", overview.qa_summary.sampled_total],
        ["qa_violation_total", overview.qa_summary.violation_total],
    ]
    row_count = len(overview.channels) + len(overview.stations_gap) + len(overview.funnel)

    if fmt == "csv":
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow([f"# {watermark}"])
        writer.writerow([f"# filters={json.dumps(overview.filters, ensure_ascii=False)}"])
        writer.writerow([])
        writer.writerows(kpi_rows[1:])
        writer.writerow([])
        writer.writerows(channel_rows[1:])
        writer.writerow([])
        writer.writerows(station_rows[1:])
        content_bytes = out.getvalue().encode("utf-8-sig")
        media_type = "text/csv; charset=utf-8"
        filename = f"cockpit_aggregate_{export_id}.csv"
    else:
        content_bytes = _build_ooxml_xlsx(
            [
                ("KPI_Overview", kpi_rows),
                ("Channels", channel_rows),
                ("Stations_Gap", station_rows),
                ("Watermark_Audit", audit_rows),
            ],
            watermark=watermark,
        )
        media_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        filename = f"cockpit_aggregate_{export_id}.xlsx"

    digest = hashlib.sha256(content_bytes).hexdigest()
    audit_row = ExportAuditRow(
        export_id=export_id,
        actor=actor,
        format=fmt,
        filters_json=json.dumps(overview.filters, ensure_ascii=False),
        row_count=row_count,
        watermark_text=watermark,
        sha256=digest,
        created_at=now,
    )
    session.add(audit_row)
    session.commit()

    audit_resp = ExportAuditResponse(
        export_id=export_id,
        actor=actor,
        format=fmt,
        filters=overview.filters,
        row_count=row_count,
        watermark_text=watermark,
        sha256=digest,
        created_at=now,
    )
    return content_bytes, media_type, filename, audit_resp


def list_export_audits(session: Session) -> list[ExportAuditResponse]:
    rows = session.scalars(select(ExportAuditRow).order_by(desc(ExportAuditRow.created_at))).all()
    return [
        ExportAuditResponse(
            export_id=r.export_id,
            actor=r.actor,
            format=r.format,  # type: ignore[arg-type]
            filters=json.loads(r.filters_json),
            row_count=r.row_count,
            watermark_text=r.watermark_text,
            sha256=r.sha256,
            created_at=r.created_at,
        )
        for r in rows
    ]

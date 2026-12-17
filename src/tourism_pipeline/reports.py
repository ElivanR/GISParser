"""Переносимые отчёты по завершённым заданиям GISParser."""

import csv
import json
from datetime import UTC, datetime
from decimal import Decimal
from html import escape
from pathlib import Path
from shutil import make_archive

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from sqlalchemy import URL

from .connectors import SOURCES
from .storage import database, enqueue, initialize, sql, status
from .worker import execute

# Технические поля справа, в HTML показываем первые N столбцов.
TABLES = {
    "jobs": (
        "Итоги заданий",
        6,
        {
            "source": "Источник",
            "territory": "Территория",
            "saved": "Сохранено",
            "duplicates": "Повторы",
            "rejected": "Карантин",
            "version": "Попытки",
            "finished": "Завершено (UTC)",
            "job": "ID задания",
            "agent": "Исполнитель",
        },
    ),
    "tourism_objects": (
        "Туристические объекты",
        5,
        {
            "external_id": "ID объекта",
            "name": "Название",
            "category": "Категория",
            "lat": "Широта",
            "lon": "Долгота",
            "attributes": "Атрибуты",
            "territory_code": "Территория",
            "source_id": "Источник",
            "job": "ID задания",
            "payload_id": "ID ответа",
        },
    ),
    "observations": (
        "Показатели",
        4,
        {
            "indicator_code": "Показатель",
            "period": "Период",
            "value": "Значение",
            "unit": "Единица",
            "dimensions": "Измерения",
            "territory_code": "Территория",
            "source_id": "Источник",
            "job": "ID задания",
            "payload_id": "ID ответа",
        },
    ),
    "text_documents": (
        "Документы",
        2,
        {
            "title": "Заголовок",
            "text": "Текст",
            "source_url": "Адрес",
            "territory_code": "Территория",
            "source_id": "Источник",
            "content_hash": "SHA-256",
            "job": "ID задания",
            "payload_id": "ID ответа",
        },
    ),
    "quarantine": (
        "Карантин",
        3,
        {
            "source_id": "Источник",
            "reason": "Причина",
            "original": "Исходная запись",
            "job": "ID задания",
            "payload_id": "ID ответа",
        },
    ),
}


def demo(folder):
    examples = {
        "overpass": "objects.json",
        "rosstat": "stat.csv",
        "culture": "article.html",
    }
    db = database(URL.create("sqlite", database=str(folder / "demo.db")))
    jobs = []
    try:
        initialize(db)
        for source, name in examples.items():
            spec = {
                "source": source,
                "territory": "demo",
                "inputs": [f"examples/{name}"],
            }
            if source == "overpass":
                spec["bbox"] = [53, 34, 54, 35]
            job = enqueue(db, spec)
            execute(db, job, 1, "local", [SOURCES[source].queue])
            jobs.append(job)
        return collect(db, jobs)
    finally:
        db.dispose()


def collect(db, jobs):
    data = {name: [] for name in TABLES}
    for job in dict.fromkeys(jobs):
        row = status(db, job)
        if row["status"] != "COMPLETED":
            raise ValueError(f"{job} — {row['status']} {row['error'] or ''}")
        spec = json.loads(row["spec"])
        stats = json.loads(row["stats"])
        table = SOURCES[spec["source"]].table
        with db.connect() as c:
            finished = sql(
                c,
                "SELECT finished FROM job_attempts WHERE job=:j AND version=:v",
                j=job,
                v=row["version"],
            ).scalar_one()
            for name in (table, "quarantine"):
                fields = ", ".join(
                    f"r.{k}" if k in ("job", "source_id") else f"t.{k}"
                    for k in TABLES[name][2]
                )
                records = (
                    sql(
                        c,
                        f"""SELECT {fields} FROM {name} t
                    JOIN raw_payloads r ON t.payload_id=r.id
                    WHERE r.job=:j AND r.version=:v ORDER BY 1,2""",
                        j=job,
                        v=row["version"],
                    )
                    .mappings()
                    .all()
                )
                expected = stats["rejected" if name == "quarantine" else "saved"]
                if len(records) != expected:
                    raise ValueError(
                        f"Данные задания {job} изменились после загрузки. Выберите более позднее задание."
                    )
                data[name].extend(dict(item) for item in records)
        data["jobs"].append(
            {
                "job": job,
                "source": spec["source"],
                "territory": spec["territory"],
                "agent": row["agent"],
                "version": row["version"],
                **stats,
                "finished": datetime.fromtimestamp(finished, UTC).strftime(
                    "%Y-%m-%d %H:%M:%S"
                ),
            }
        )
    return data


def spreadsheet_value(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def write_tables(folder, data):
    book = Workbook()
    book.remove(book.active)
    for name, (title, _, columns) in TABLES.items():
        sheet = book.create_sheet(title)
        sheet.append(list(columns.values()))
        with (folder / f"{name}.csv").open(
            "w", encoding="utf-8-sig", newline=""
        ) as file:
            writer = csv.writer(file, delimiter=";")
            writer.writerow(columns)
            for record in data[name]:
                values = [
                    record[k] if k == "value" else spreadsheet_value(record[k])
                    for k in columns
                ]
                writer.writerow(values)
                if name == "observations":
                    number = Decimal(record["value"])
                    if (
                        len(number.as_tuple().digits) <= 15
                        and -307 <= number.adjusted() <= 307
                    ):
                        values[list(columns).index("value")] = number
                sheet.append(values)
        sheet.freeze_panes = "B2"
        sheet.auto_filter.ref = sheet.dimensions
        for cell in sheet[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="145664")
            column = get_column_letter(cell.column)
            sheet.column_dimensions[column].width = min(
                60, 5 + max(len(str(v.value)) for v in sheet[column])
            )
    book.save(folder / "results.xlsx")
    features = [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [r["lon"], r["lat"]]},
            "properties": {k: v for k, v in r.items() if k not in ("lat", "lon")},
        }
        for r in data["tourism_objects"]
    ]
    (folder / "objects.geojson").write_text(
        json.dumps(
            {"type": "FeatureCollection", "features": features},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


def html_report(data, is_demo):
    jobs = data["jobs"]
    totals = {k: sum(r[k] for r in jobs) for k in ("saved", "duplicates", "rejected")}
    title = "Демонстрационный прогон" if is_demo else "Результаты загрузки"
    note = (
        "Учебные файлы из examples · Локальная SQLite · Данные вымышлены"
        if is_demo
        else "Выбранные завершённые задания"
    )
    osm_links = not is_demo and any(
        job["source"] in ("osm_map", "overpass") for job in jobs
    )
    if osm_links:
        note += ' · <a href="https://www.openstreetmap.org/copyright">© OpenStreetMap contributors</a> · ODbL 1.0'
    cards = [
        (sum(totals.values()), "Входных записей"),
        (totals["saved"], "Сохранено"),
        (totals["duplicates"], "Повторов"),
        (totals["rejected"], "В карантине"),
    ]
    metrics = "".join(
        f"<div><strong>{value}</strong>{label}</div>" for value, label in cards
    )
    sections = []
    for name, (heading, count, columns) in TABLES.items():
        if not data[name]:
            continue
        keys = list(columns)[:count]
        headers = "".join(f"<th>{columns[k]}</th>" for k in keys)
        rows = []
        for record in data[name]:
            cells = "".join(
                "<td>"
                + escape(str(record[k] if record[k] is not None else "—"))
                + "</td>"
                for k in keys
            )
            if (
                osm_links
                and name == "tourism_objects"
                and record["source_id"] in ("osm_map", "overpass")
            ):
                key = escape(record["external_id"])
                cells = cells.replace(
                    f"<td>{key}</td>",
                    f'<td><a href="https://www.openstreetmap.org/{key}">{key}</a></td>',
                    1,
                )
            rows.append(f"<tr>{cells}</tr>")
        sections.append(
            f"<section><h2>{heading}</h2><table><thead><tr>{headers}</tr></thead><tbody>{''.join(rows)}</tbody></table></section>"
        )
    date = max(r["finished"] for r in jobs)
    return f"""<!doctype html><html lang="ru"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>GISParser · {title}</title>
<style>
*{{box-sizing:border-box}}body{{margin:0 auto;padding:32px 5%;max-width:1160px;font:15px/1.45 'Segoe UI',sans-serif;color:#183748;background:#f5f8fa}}
header{{border-top:5px solid #087c78;padding-top:14px}}header b{{color:#08736f;letter-spacing:1px}}time{{float:right}}
h1{{font-size:clamp(24px,4vw,36px);margin:14px 0 0}}p{{margin:4px 0 18px;color:#425b69}}
main{{display:grid;grid-template-columns:repeat(4,1fr);gap:10px}}main div{{padding:14px 20px;background:#133e50;color:white;border-radius:8px}}
main div:nth-child(2){{background:#056f68}}main div:last-child{{background:#8c481f}}strong{{display:block;font-size:30px}}
section{{margin-top:22px;overflow:auto}}h2{{font-size:18px;margin:0 0 8px}}table{{border-collapse:collapse;width:100%;background:white;text-align:left}}
td,th{{padding:9px 13px;border-bottom:1px solid #d5e0e6;overflow-wrap:anywhere}}th{{background:#e2eef1;color:#154759}}
footer{{margin-top:24px;color:#496374}}@media(max-width:650px){{main{{grid-template-columns:1fr 1fr}}table{{min-width:540px}}time{{float:none;display:block}}}}
@media print{{body{{padding:0;font-size:10pt;background:white}}section{{break-inside:avoid;overflow:visible;margin-top:12px}}td,th{{padding:4px 6px}}main div{{color:#183748!important;background:white!important;border:1px solid}}strong{{font-size:18pt}}}}
</style><header><b>GISParser</b><time>{date} UTC</time><h1>{title}</h1><p>{note}</p></header>
<main>{metrics}</main>{"".join(sections)}
<footer>Повторы исключены внутри задания. Отклонённые записи сохранены отдельно с причиной. Прочерк означает отсутствие значения.</footer></html>"""


def export(folder, db=None, jobs=None):
    folder = Path(folder).resolve()
    archive = Path(str(folder) + ".zip")
    if archive.exists():
        raise FileExistsError(archive)
    folder.mkdir(parents=True, exist_ok=False)
    data = demo(folder) if db is None else collect(db, jobs)
    write_tables(folder, data)
    (folder / "report.html").write_text(html_report(data, db is None), encoding="utf-8")
    make_archive(str(folder), "zip", folder)
    return folder / "report.html"

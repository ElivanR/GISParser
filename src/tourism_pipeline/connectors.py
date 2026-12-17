import csv
import hashlib
import io
import json
import math
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from bs4 import BeautifulSoup
from openpyxl import load_workbook


def clean(value):
    if value is None or isinstance(value, (dict, list, bool)):
        raise ValueError("Ожидалось непустое поле")
    result = " ".join(str(value).split())
    if not result:
        raise ValueError("Пустое поле")
    return result


def digest(data):
    return hashlib.sha256(data).hexdigest()


def bounds(box):
    south, west, north, east = map(float, box)
    if not (-90 <= south < north <= 90 and -180 <= west < east <= 180):
        raise ValueError("Некорректный bbox")
    return south, west, north, east


def query(box):
    area = ",".join(map(str, bounds(box)))
    return f'[out:json][timeout:25];nwr["tourism"]({area});out center;'


def osm_rows(data):
    body = json.loads(data)
    if (
        not isinstance(body, dict)
        or body.get("remark")
        or not isinstance(body.get("elements"), list)
    ):
        raise ValueError("Неполный ответ Overpass или неверная схема")
    return body["elements"]


def map_rows(data):
    """Фрагмент /api/0.6/map.json с узлами и ссылками на них в ways."""
    body = json.loads(data)
    if (
        not isinstance(body, dict)
        or not isinstance(body.get("elements"), list)
        or "bounds" not in body
    ):
        raise ValueError("Ожидался JSON карты OpenStreetMap с границами")
    elements = body["elements"]
    nodes = {r["id"]: r for r in elements if r.get("type") == "node"}
    for row in elements:
        if "tourism" not in row.get("tags", {}):
            continue
        if row.get("type") == "way":
            refs = row.get("nodes", [])
            if refs and all(ref in nodes for ref in refs):
                center = {}
                for axis in ("lat", "lon"):
                    values = [nodes[ref].get(axis) for ref in refs]
                    if all(
                        type(x) in (float, int) and math.isfinite(x) for x in values
                    ):
                        center[axis] = round((min(values) + max(values)) / 2, 8)
                row = {**row, "center": center}
        yield row


def osm(row, spec, url):
    kind = row["type"]
    if (
        kind not in ("node", "way", "relation")
        or type(row["id"]) is not int
        or row["id"] <= 0
    ):
        raise ValueError("Некорректный идентификатор OSM")
    if kind != "node" and not row.get("center"):
        raise ValueError("Нет центра объекта или не хватает узлов контура")
    point = row if kind == "node" else row["center"]
    lat, lon = (float(clean(point[k])) for k in ("lat", "lon"))
    s, w, n, e = bounds(spec["bbox"])
    if not (
        math.isfinite(lat) and math.isfinite(lon) and s <= lat <= n and w <= lon <= e
    ):
        raise ValueError("Точка вне bbox территории")
    tags = row["tags"]
    return {
        "external_id": f"{kind}/{row['id']}",
        "name": clean(tags["name"]) if tags.get("name") else None,
        "category": clean(tags["tourism"]).lower(),
        "lat": lat,
        "lon": lon,
        "attributes": json.dumps(tags, ensure_ascii=False, allow_nan=False),
    }


FIELDS = {"territory_code", "indicator_code", "period", "value", "unit"}


def table_rows(data):
    if data.startswith(b"PK"):
        book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        try:
            rows = list(book.active.values)
        finally:
            book.close()
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("cp1251")
        dialect = csv.Sniffer().sniff(
            text.splitlines()[0] if text else "", delimiters=";,\t"
        )
        rows = list(csv.reader(io.StringIO(text), dialect))
    if not rows:
        raise ValueError("Нет заголовка таблицы")
    header = [clean(k).lower() for k in rows[0]]
    if not FIELDS.issubset(header) or len(set(header)) != len(header):
        raise ValueError("Неверные столбцы таблицы")
    for cells in rows[1:]:
        if cells:
            yield (
                dict(zip(header, cells))
                if len(cells) == len(header)
                else {"invalid_row": cells}
            )


def observation(row, spec, url):
    fields = {k: clean(row[k]) for k in FIELDS}
    if fields.pop("territory_code") != spec["territory"]:
        raise ValueError("Территория не соответствует заданию")
    period = fields["period"]
    if not re.fullmatch(r"[0-9]{4}(-(0[1-9]|1[0-2]))?", period):
        raise ValueError("Ожидался год или месяц YYYY-MM")
    value = Decimal(fields["value"].replace(" ", "").replace(",", "."))
    if not value.is_finite():
        raise ValueError("Некорректное значение")
    unit = fields["unit"].lower()
    fields["unit"] = {
        "чел.": "people",
        "человек": "people",
        "мест": "places",
        "места": "places",
        "%": "percent",
    }.get(unit, unit)
    fields["value"] = str(value)
    fields["dimensions"] = json.dumps(
        {k: v for k, v in row.items() if k not in FIELDS},
        sort_keys=True,
        ensure_ascii=False,
        default=str,
    )
    return fields


def html_rows(data):
    soup = BeautifulSoup(data, "html.parser")
    for tag in soup.select("script,style,nav,footer,noscript"):
        tag.decompose()
    article = soup.select_one("article") or soup.select_one("main") or soup
    title = article.find("h1") or soup.find("h1") or soup.title
    paragraphs = article.find_all("p")
    if not title or not paragraphs:
        raise ValueError("В HTML нет заголовка или абзацев")
    return [
        {
            "title": title.get_text(" ", strip=True),
            "text": " ".join(p.get_text(" ", strip=True) for p in paragraphs),
        }
    ]


def document(row, spec, url):
    title, text = clean(row["title"]), clean(row["text"])
    return {
        "source_url": url,
        "title": title,
        "text": text,
        "content_hash": digest((title + "\n" + text).encode()),
    }


@dataclass(frozen=True)
class Connector:
    queue: str
    extract: Callable[[bytes], Iterable[dict]]
    normalize: Callable[[dict, dict, str], dict]
    table: str
    keys: tuple[str, ...]


SOURCES = {
    "osm_map": Connector("geo", map_rows, osm, "tourism_objects", ("external_id",)),
    "overpass": Connector("geo", osm_rows, osm, "tourism_objects", ("external_id",)),
    "rosstat": Connector(
        "file",
        table_rows,
        observation,
        "observations",
        ("territory_code", "indicator_code", "period", "dimensions"),
    ),
    "culture": Connector(
        "html",
        html_rows,
        document,
        "text_documents",
        ("source_url", "content_hash"),
    ),
}


def process(spec, url, data):
    connector = SOURCES[spec["source"]]
    for row in connector.extract(data):
        try:
            if not isinstance(row, dict):
                raise TypeError("Ожидалась запись")
            result = connector.normalize(row, spec, url)
        except (
            ValueError,
            TypeError,
            KeyError,
            InvalidOperation,
            OverflowError,
        ) as error:
            yield None, (json.dumps(row, ensure_ascii=False, default=str), str(error))
        else:
            yield dict(result, territory_code=spec["territory"]), None

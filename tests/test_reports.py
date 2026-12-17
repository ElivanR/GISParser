import csv
import json
from zipfile import ZipFile

import pytest
from bs4 import BeautifulSoup
from openpyxl import load_workbook
from sqlalchemy import URL

from tourism_pipeline.reports import export
from tourism_pipeline.storage import database, sql


def test_demo(tmp_path):
    folder = tmp_path / "demo"
    report = export(folder)
    soup = BeautifulSoup(report.read_text(encoding="utf-8"), "html.parser")
    assert [s.text for s in soup.select("strong")] == ["8", "5", "1", "2"]
    assert "Территория не соответствует заданию" in soup.text
    with ZipFile(tmp_path / "demo.zip") as archive:
        assert archive.testzip() is None
        assert set(archive.namelist()) == {file.name for file in folder.iterdir()}
    book = load_workbook(folder / "results.xlsx")
    assert len(book.worksheets) == 5
    assert book["Показатели"]["C3"].value == 45.5
    points = json.loads((folder / "objects.geojson").read_text(encoding="utf8"))
    assert points["features"][0]["geometry"]["coordinates"] == [34.35, 53.25]
    with pytest.raises(FileExistsError):
        export(folder)


def test_select_job(tmp_path):
    folder = tmp_path / "demo"
    export(folder)
    db = database(URL.create("sqlite", database=str(folder / "demo.db")))
    with db.begin() as c:
        job = sql(c, "SELECT id FROM ingestion_jobs WHERE queue='html'").scalar_one()
        sql(
            c,
            "UPDATE text_documents SET title='=1+1', text='<script>alert(1)</script>'",
        )
    selected = tmp_path / "selected"
    report = export(selected, db, [job, job])
    assert "<script>" not in report.read_text(encoding="utf8")
    assert not (selected / "demo.db").exists()
    assert load_workbook(selected / "results.xlsx")["Документы"]["A2"].data_type == "s"
    with (selected / "jobs.csv").open(encoding="utf-8-sig") as file:
        assert [r["job"] for r in csv.DictReader(file, delimiter=";")] == [job]
    with db.begin() as c:
        sql(c, "DELETE FROM text_documents")
    with pytest.raises(ValueError, match="изменились"):
        export(tmp_path / "changed", db, [job])
    db.dispose()

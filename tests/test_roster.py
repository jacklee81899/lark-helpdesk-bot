import json
import os

from helpdesk import roster


class FakeClient:
    def __init__(self, fail_tab=None):
        self.fail_tab = fail_tab

    def spreadsheet_token(self, token):
        return "shtOBJ123", "sheet"

    def sheets_of(self, ss):
        return [
            {"sheet_id": "SHEET01", "title": "Nov",
             "grid_properties": {"row_count": 40, "column_count": 12}},
            {"sheet_id": "ZZZ999", "title": "Oct",
             "grid_properties": {"row_count": 40, "column_count": 12}},
        ]

    def sheet_values(self, ss, sheet_id, cell_range="A1:AZ300"):
        if sheet_id == self.fail_tab:
            raise RuntimeError("99991672: permission denied")
        return [["Name", "1", "2"], ["Alex Tan", "10-19", "OFF"]]


def test_dump_writes_every_tab(tmp_path):
    path = tmp_path / "d.json"
    out = roster.dump(FakeClient(), str(path))
    assert out["spreadsheet_token"] == "shtOBJ123"
    assert len(out["sheets"]) == 2
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["sheets"][0]["values"][1][0] == "Alex Tan"
    assert saved["wanted_sheet_id"] == "SHEET01"


def test_dump_survives_one_unreadable_tab(tmp_path):
    out = roster.dump(FakeClient(fail_tab="ZZZ999"), str(tmp_path / "d.json"))
    assert "error" in out["sheets"][1]
    assert out["sheets"][0]["values"]          # the good tab still came through


def test_summary_marks_the_linked_tab(tmp_path):
    out = roster.dump(FakeClient(), str(tmp_path / "d.json"))
    text = roster.summary(out)
    assert "Nov" in text and "the one in your link" in text
    assert "2 rows read" in text

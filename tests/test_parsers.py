"""Tests for .csv, .xlsx (sharedStrings & inlineStr), .numbers, and allocation order parsers."""

from __future__ import annotations

import io
import unittest
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

from allocator.parsers import (
    is_default_zero_class_subject,
    parse_allocation_order,
    parse_student_choices,
    read_xlsx_sheets,
    suggest_subject_config,
)
from allocator.sample_data import generate_sample_csvs

FORM_A_PATH = Path(
    "/Users/teacher/Library/CloudStorage/GoogleDrive-kenwong@wahyan.edu.hk"
    "/My Drive/2627/Subject Selection/Form A - Mock Subject Selection (Responses).numbers"
)


def _make_shared_strings_xlsx(sheets: list[tuple[str, list[list[object]]]]) -> bytes:
    """Build a valid .xlsx using xl/sharedStrings.xml to test shared-string parsing."""
    ns_main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    ns_rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    shared: list[str] = []
    shared_idx: dict[str, int] = {}

    def ss_id(text: str) -> int:
        if text not in shared_idx:
            shared_idx[text] = len(shared)
            shared.append(text)
        return shared_idx[text]

    def col_l(n: int) -> str:
        out = []
        while n > 0:
            n, r = divmod(n - 1, 26)
            out.append(chr(65 + r))
        return "".join(reversed(out))

    ws_xmls: list[tuple[str, str]] = []
    for sname, rows in sheets:
        r_xml = []
        for r_i, row in enumerate(rows, start=1):
            c_xml = []
            for c_i, val in enumerate(row, start=1):
                if val is None or val == "":
                    continue
                ref = f"{col_l(c_i)}{r_i}"
                if isinstance(val, (int, float)) and not isinstance(val, bool):
                    c_xml.append(f'<c r="{ref}"><v>{val}</v></c>')
                else:
                    c_xml.append(f'<c r="{ref}" t="s"><v>{ss_id(str(val))}</v></c>')
            r_xml.append(f'<row r="{r_i}">{"".join(c_xml)}</row>')
        ws_xmls.append(
            (
                sname,
                f'<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="{ns_main}">'
                f'<sheetData>{"".join(r_xml)}</sheetData></worksheet>',
            )
        )

    ss_items = "".join(f"<si><t>{escape(s)}</t></si>" for s in shared)
    ss_xml = f'<?xml version="1.0" encoding="UTF-8"?><sst xmlns="{ns_main}" count="{len(shared)}" uniqueCount="{len(shared)}">{ss_items}</sst>'
    wb_sheets = "".join(
        f'<sheet name="{escape(sname)}" sheetId="{i}" r:id="rId{i}"/>'
        for i, (sname, _) in enumerate(ws_xmls, start=1)
    )
    wb_xml = f'<?xml version="1.0" encoding="UTF-8"?><workbook xmlns="{ns_main}" xmlns:r="{ns_rel}"><sheets>{wb_sheets}</sheets></workbook>'
    rels_items = "".join(
        f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>'
        for i in range(1, len(ws_xmls) + 1)
    ) + f'<Relationship Id="rId{len(ws_xmls)+1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/>'
    wb_rels = f'<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{rels_items}</Relationships>'

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("xl/workbook.xml", wb_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", wb_rels)
        zf.writestr("xl/sharedStrings.xml", ss_xml)
        for i, (_, xml_s) in enumerate(ws_xmls, start=1):
            zf.writestr(f"xl/worksheets/sheet{i}.xml", xml_s)
    return buf.getvalue()


def _make_inline_str_xlsx(rows: list[list[object]], sheet_name: str = "3A") -> bytes:
    """Build a valid .xlsx using inlineStr cells."""
    from allocator.exporter import build_worksheet_xml

    ns_main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    ns_rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    ws_xml = build_worksheet_xml(rows, {1})
    wb_xml = f'<?xml version="1.0" encoding="UTF-8"?><workbook xmlns="{ns_main}" xmlns:r="{ns_rel}"><sheets><sheet name="{escape(sheet_name)}" sheetId="1" r:id="rId1"/></sheets></workbook>'
    wb_rels = '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>'

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("xl/workbook.xml", wb_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", wb_rels)
        zf.writestr("xl/worksheets/sheet1.xml", ws_xml)
    return buf.getvalue()


class TestParsers(unittest.TestCase):
    def test_csv_utf8_bom_and_plain(self) -> None:
        choices_bytes, _ = generate_sample_csvs(seed=42, students_per_class=6)
        parsed_bom = parse_student_choices(choices_bytes, "demo.csv")
        self.assertEqual(parsed_bom["total_students"], 24)
        self.assertEqual(len(parsed_bom["subjects"]), 10)
        self.assertTrue(parsed_bom["validation"]["valid"])
        self.assertEqual(parsed_bom["class_counts"], {"3A": 6, "3B": 6, "3C": 6, "3D": 6})
        # Also verify plain UTF-8 without BOM
        plain_bytes = choices_bytes.decode("utf-8-sig").encode("utf-8")
        parsed_plain = parse_student_choices(plain_bytes, "demo_plain.csv")
        self.assertEqual(parsed_plain["total_students"], 24)
        self.assertEqual(parsed_plain["students"][0]["chi_name"], parsed_bom["students"][0]["chi_name"])

    def test_xlsx_shared_strings_and_inline_str(self) -> None:
        rows_a = [
            ["ID", "#", "Name", "姓名", "Phy", "Chem", "Bio", "Econ"],
            [1001, 1, "Chan Tai Man", "陳大文", "1st", "2nd", "3rd", "4th"],
            [1002, 2, "Wong Siu Ming", "黃小明", 2, 1, 4, 3],
        ]
        rows_b = [
            ["ID", "#", "Name", "姓名", "Phy", "Chem", "Bio", "Econ"],
            [1003, 1, "Lee Ho Yin", "李浩賢", "3rd", "1st", "2nd", "4th"],
        ]
        xlsx_ss = _make_shared_strings_xlsx([("3A", rows_a), ("3B", rows_b)])
        parsed_ss = parse_student_choices(xlsx_ss, "multi_shared.xlsx")
        self.assertEqual(parsed_ss["total_students"], 3)
        self.assertEqual(parsed_ss["class_counts"], {"3A": 2, "3B": 1})
        self.assertEqual(parsed_ss["students"][0]["ranks"], [1, 2, 3, 4])
        self.assertEqual(parsed_ss["students"][1]["ranks"], [2, 1, 4, 3])
        self.assertEqual(parsed_ss["students"][2]["class"], "3B")
        self.assertEqual(parsed_ss["students"][2]["chi_name"], "李浩賢")

        xlsx_inline = _make_inline_str_xlsx(rows_a, sheet_name="3A")
        parsed_in = parse_student_choices(xlsx_inline, "inline.xlsx")
        self.assertEqual(parsed_in["total_students"], 2)
        self.assertEqual(parsed_in["students"][0]["chi_name"], "陳大文")
        self.assertEqual(len(read_xlsx_sheets(xlsx_inline)), 1)

    def test_allocation_order_format_a_ranks_and_marks_and_overall(self) -> None:
        choices_csv = (
            "Class,#,ID,Name,姓名,Phy,Chem,Bio,Econ\n"
            "3A,1,101,Alex,陳一,1st,2nd,3rd,4th\n"
            "3A,2,102,Ben,黃二,1st,2nd,3rd,4th\n"
            "3A,3,103,Chris,李三,1st,2nd,3rd,4th\n"
        ).encode("utf-8")
        cohort = parse_student_choices(choices_csv, "choices.csv")

        # Format A: Ranks (1 = highest) with Overall fallback for Econ
        rank_csv = (
            "ID,Overall,Phy,Chem,Bio\n"
            "101,3,2,1,3\n"
            "102,1,1,3,2\n"
            "103,2,3,2,1\n"
            "999,4,4,4,4\n"
        ).encode("utf-8")
        res_rank = parse_allocation_order(
            rank_csv, "ranks.csv", cohort["students"], cohort["subjects"], format_hint="auto", value_type="rank"
        )
        self.assertEqual(res_rank["detected_format"], "matrix_rank")
        self.assertTrue(res_rank["has_overall_fallback"])
        self.assertEqual(res_rank["unmatched_ids"], ["999"])
        self.assertEqual(res_rank["order_ranks"]["102"]["Phy"], 1)
        self.assertEqual(res_rank["order_ranks"]["101"]["Chem"], 1)
        self.assertEqual(res_rank["order_ranks"]["103"]["Bio"], 1)
        # Econ uses Overall fallback: 102 (1) > 103 (2) > 101 (3)
        self.assertEqual(res_rank["order_ranks"]["102"]["Econ"], 1)
        self.assertEqual(res_rank["order_ranks"]["103"]["Econ"], 2)
        self.assertEqual(res_rank["order_ranks"]["101"]["Econ"], 3)

        # Format A: Marks (higher = highest)
        mark_csv = (
            "Class,#,Overall,Phy,Chem,Bio,Econ\n"
            "3A,1,70,92.5,60,75,80\n"
            "3A,2,85,80.0,95,88,70\n"
            "3A,3,78,85.0,70,90,91\n"
        ).encode("utf-8")
        res_mark = parse_allocation_order(
            mark_csv, "marks.csv", cohort["students"], cohort["subjects"], format_hint="matrix", value_type="mark"
        )
        self.assertEqual(res_mark["detected_format"], "matrix_mark")
        self.assertEqual(res_mark["order_ranks"]["101"]["Phy"], 1)
        self.assertEqual(res_mark["order_ranks"]["102"]["Chem"], 1)
        self.assertEqual(res_mark["order_ranks"]["103"]["Bio"], 1)
        self.assertEqual(res_mark["order_ranks"]["103"]["Econ"], 1)

    def test_allocation_order_format_b_ordered_lists_and_format_c_blank(self) -> None:
        choices_csv = (
            "Class,#,ID,Name,姓名,Phy,Chem,Bio,Econ\n"
            "3W,1,201,Alex,陳一,1st,2nd,3rd,4th\n"
            "3W,2,202,Ben,黃二,1st,2nd,3rd,4th\n"
            "3Y,1,203,Chris,李三,1st,2nd,3rd,4th\n"
        ).encode("utf-8")
        cohort = parse_student_choices(choices_csv, "choices.csv")

        # Format B: Ordered lists using mixed ID and Class-# notation
        lists_csv = (
            "Phy,Chem,Bio,Econ\n"
            "3Y-1,202,201,3W-2\n"
            "201,3Y-1,3W-2,201\n"
            "3W-2,201,203,3Y-1\n"
        ).encode("utf-8")
        res_lists = parse_allocation_order(
            lists_csv, "lists.csv", cohort["students"], cohort["subjects"], format_hint="auto"
        )
        self.assertEqual(res_lists["detected_format"], "ordered_lists")
        self.assertEqual(res_lists["total_matched_students"], 3)
        self.assertEqual(res_lists["order_ranks"]["203"]["Phy"], 1)
        self.assertEqual(res_lists["order_ranks"]["201"]["Phy"], 2)
        self.assertEqual(res_lists["order_ranks"]["202"]["Phy"], 3)
        self.assertEqual(res_lists["order_ranks"]["202"]["Chem"], 1)

        # Format C: Blank mock mode
        res_blank = parse_allocation_order(None, "", cohort["students"], cohort["subjects"])
        self.assertFalse(res_blank["active"])
        self.assertEqual(res_blank["detected_format"], "blank")

    def test_external_electives_and_trailing_empty_rows(self) -> None:
        # CSV with external subject columns, sparse "3rd"/"4th"/"replace"/"extra", explicit count, and trailing empty rows
        csv_bytes = (
            "Class,#,ID,Name,姓名,Phy,Chem,Bio,Econ,Music,ERS,PE,External,In_School_Electives\n"
            '3A,1,301,Alex,陳一,1st,2nd,3rd,4th,"Yes, Music as a 3rd elective",,,,\n'
            '3A,2,302,Ben,黃二,2nd,1st,3rd,4th,,"3rd",,,\n'
            '3A,3,303,Chris,李三,1st,3rd,2nd,4th,,,"Yes, PE as a 4th elective",,\n'
            '3A,4,304,Dan,張四,3rd,2nd,1st,4th,,,,"ApL Design (3rd)",\n'
            '3A,5,305,Eric,劉五,1st,2nd,4th,3th,,,,,2\n'
            ",,,,,,,,,,,,,\n"
            ",,,,,,,,,,,,,\n"
        ).encode("utf-8")
        parsed = parse_student_choices(csv_bytes, "ext_test.csv")
        self.assertEqual(parsed["total_students"], 5)
        self.assertEqual(parsed["subjects"], ["Phy", "Chem", "Bio", "Econ"])
        self.assertEqual(parsed["reduced_load_students"], 4)
        self.assertEqual(parsed["extra_elective_students"], 1)
        self.assertEqual(parsed["required_in_school_seats"], 4 * 2 + 1 * 3)
        self.assertEqual(parsed["validation"]["skipped_rows"], 0)
        self.assertEqual(parsed["students"][0]["external_3rd"], ["Music"])
        self.assertEqual(parsed["students"][1]["external_3rd"], ["ERS"])
        self.assertEqual(parsed["students"][2]["external_4th"], ["PE"])
        self.assertEqual(parsed["students"][3]["external_3rd"], ["ApL Design"])
        self.assertEqual(parsed["students"][4]["in_school_electives"], 2)

        # Also check trailing empty row handling in .xlsx
        rows_xlsx = [
            ["ID", "#", "Name", "姓名", "Phy", "Chem", "Bio", "Econ", "Music"],
            [1001, 1, "Chan Tai Man", "陳大文", "1st", "2nd", "3rd", "4th", "Yes, Music as a 3rd elective"],
            [1002, 2, "Wong Siu Ming", "黃小明", 2, 1, 4, 3, None],
            [None, None, None, None, None, None, None, None, None],
        ]
        xlsx_bytes = _make_shared_strings_xlsx([("3A", rows_xlsx)])
        parsed_xlsx = parse_student_choices(xlsx_bytes, "ext_trailing.xlsx")
        self.assertEqual(parsed_xlsx["total_students"], 2)
        self.assertEqual(parsed_xlsx["subjects"], ["Phy", "Chem", "Bio", "Econ"])
        self.assertEqual(parsed_xlsx["reduced_load_students"], 1)
        self.assertEqual(parsed_xlsx["required_in_school_seats"], 5)
        # External-3rd student (1001, k_i=2) counts only 1st & 2nd toward primary top_3 demand (Bio 3rd excluded)
        self.assertEqual(parsed_xlsx["demand"]["Bio"]["3rd"], 1)
        self.assertEqual(parsed_xlsx["demand"]["Bio"]["top_3"], 0)
        self.assertEqual(parsed_xlsx["demand"]["Econ"]["top_3"], 1)
        self.assertEqual(
            sum(parsed_xlsx["demand"][s]["top_3"] for s in parsed_xlsx["subjects"]),
            parsed_xlsx["required_in_school_seats"],
        )

    @unittest.skipUnless(FORM_A_PATH.is_file(), "Real Form A .numbers file not present on this machine")
    def test_real_form_a_numbers_parsing(self) -> None:
        parsed = parse_student_choices(FORM_A_PATH.read_bytes(), FORM_A_PATH.name)
        self.assertEqual(parsed["total_students"], 142)
        self.assertEqual(parsed["class_counts"], {"3W": 35, "3Y": 36, "3H": 35, "3K": 36})
        self.assertEqual(
            parsed["subjects"],
            ["Phy", "Chem", "Bio", "Econ", "BAFS", "Geog", "Hist", "C.Hist", "ICT", "VA"],
        )
        self.assertTrue(parsed["validation"]["valid"])
        self.assertEqual(parsed["validation"]["skipped_rows"], 0)
        self.assertEqual(parsed["reduced_load_students"], 8)
        self.assertEqual(parsed["extra_elective_students"], 9)
        self.assertEqual(parsed["required_in_school_seats"], 418)
        self.assertEqual(parsed["demand"]["Chem"]["top_3"], 104)
        self.assertEqual(parsed["demand"]["Phy"]["top_3"], 89)
        self.assertEqual(parsed["demand"]["Bio"]["top_3"], 68)
        self.assertEqual(parsed["demand"]["Econ"]["top_3"], 74)
        self.assertEqual(parsed["demand"]["VA"]["top_3"], 6)
        self.assertEqual(sum(parsed["demand"][s]["top_3"] for s in parsed["subjects"]), 418)
        md = parsed["math_demand"]
        self.assertEqual(md["m1_only"], 28)
        self.assertEqual(md["m2_only"], 7)
        self.assertEqual(md["m1_backup_m2"], 47)
        self.assertEqual(md["m2_backup_m1"], 45)
        self.assertEqual(md["none"], 15)
        self.assertEqual(md["m1_1st"], 75)
        self.assertEqual(md["m2_1st"], 52)
        self.assertEqual(md["m1_backup"], 45)
        self.assertEqual(md["m2_backup"], 47)
        self.assertEqual(md["total_applicants"], 127)
        va_cfg = next(c for c in parsed["suggested_config"] if c["subject"] == "VA")
        self.assertEqual((va_cfg["min_classes"], va_cfg["max_classes"]), (0, 0))
        self.assertEqual(sum(c["min_classes"] for c in parsed["suggested_config"]), 15)
        self.assertEqual(sum(c["max_classes"] for c in parsed["suggested_config"]), 15)

    def test_suggest_subject_config_defaults_va_and_aliases_to_zero(self) -> None:
        for alias in ("VA", "va", "Visual Arts", "visual art", "V.A.", "Choice [Visual Arts]"):
            self.assertTrue(is_default_zero_class_subject(alias), alias)
        for offered_subj in ("Phy", "Chem", "ICT", "Hist", "C.Hist"):
            self.assertFalse(is_default_zero_class_subject(offered_subj), offered_subj)

        subjects = ["Phy", "Chem", "Bio", "Hist", "C.Hist", "Visual Arts"]
        demand = {
            "Phy": {"top_3": 64},
            "Chem": {"top_3": 64},
            "Bio": {"top_3": 32},
            "Hist": {"top_3": 4},
            "C.Hist": {"top_3": 6},
            "Visual Arts": {"top_3": 45},  # Even high demand defaults to 0..0 until teacher opts in
        }
        cfg = suggest_subject_config(subjects, demand, n_blocks=3, default_cap=32)
        by_subj = {c["subject"]: c for c in cfg}
        self.assertIn("Visual Arts", by_subj)
        self.assertEqual((by_subj["Visual Arts"]["min_classes"], by_subj["Visual Arts"]["max_classes"]), (0, 0))
        # VA does not consume the 2-subject low-demand 0..1 flexible range budget
        self.assertEqual((by_subj["Hist"]["min_classes"], by_subj["Hist"]["max_classes"]), (0, 1))
        self.assertEqual((by_subj["C.Hist"]["min_classes"], by_subj["C.Hist"]["max_classes"]), (0, 1))
        self.assertEqual((by_subj["Phy"]["min_classes"], by_subj["Phy"]["max_classes"]), (2, 2))


if __name__ == "__main__":
    unittest.main()

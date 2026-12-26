"""Regression checks for the offline, two-page student guide."""
import base64
import io
import re
import unittest
import xml.etree.ElementTree as ET
import zipfile
import zlib

from allocator import guideline_export as export
from allocator import guidelines


def pdf_streams(pdf):
    """Read compressed page text and embedded assets using only the standard library."""
    start = int(pdf.rsplit(b"startxref\n", 1)[1].splitlines()[0])
    index = pdf[start:].splitlines()
    assert index[0] == b"xref"
    for i, line in enumerate(index[3:2 + int(index[1].split()[1])], 1):
        offset = int(line.split()[0])
        assert pdf[offset:].startswith(f"{i} 0 obj\n".encode())
        header = pdf[offset:].split(b"endobj", 1)[0].split(b"\nstream\n", 1)[0]
        if b" /Length " in header:
            length = int(re.search(rb"/Length (\d+)", header).group(1))
            begin = pdf.index(b"\nstream\n", offset) + len(b"\nstream\n")
            yield header, zlib.decompress(pdf[begin:begin+length])


class TestGuidelineExport(unittest.TestCase):
    def setUp(self):
        year = "2026-2027"
        self.content, _ = guidelines.content(year, guidelines.new_draft(year))

    def test_preview_and_pdf_share_all_text_and_boundaries(self):
        self.content["contact"] = r"Mr Chan (F.3) & Ms Ho  •  A\B — ’26"
        preview = export.build_preview(self.content)
        self.assertEqual(len(preview["pages"]), 2)
        self.assertEqual(preview["issues"], [])
        pdf = export.build_pdf(self.content)
        self.assertTrue(pdf.startswith(b"%PDF-"))
        self.assertEqual(pdf.count(b"/Type /Page "), 2)
        self.assertIn(b"/Subtype /Link", pdf)
        self.assertIn(f"/URI ({export.PORTAL})".encode(), pdf)
        streams = list(pdf_streams(pdf))
        self.assertEqual(len(streams), 4)
        pages = [data for header, data in streams if b"/Image" not in header]
        for ops, data in zip(preview["pages"], pages, strict=True):
            lines = [op["text"] for op in ops if op["kind"] == "text"]
            self.assertIn("Draft for review", lines)
            self.assertEqual(lines, [bytes.fromhex(t.decode()).decode("cp1252")
                                     for t in re.findall(rb"<([0-9a-f]*)> Tj", data)])
            for op in ops:
                self.assertGreaterEqual(op["x"], 0)
                self.assertGreaterEqual(op["y"], 0)
                self.assertLessEqual(op["y"]+op.get("h", 0), preview["height"])
                width = (export._width(op["text"], op["size"], op["bold"])
                         if op["kind"] == "text" else op["w"])
                self.assertLessEqual(op["x"] + width, preview["width"])

    def test_timetable_dividers_follow_edited_group_sizes(self):
        self.content["timetable"] = [
            ["Core", "English", "7"], ["Core", "Mathematics", "6"],
            ["Electives", "X1   Physics / Biology", "5"],
            ["Other learning experiences", "Homeroom", "6"],
            ["Other learning experiences", "Physical Education", "2"],
        ]
        page = export.build_preview(self.content)["pages"][1]
        rules = [op for op in page if op["kind"] == "rect" and op["w"] == export.CONTENT]
        self.assertEqual(len(rules), 2)
        positions = {op["text"]: op["y"] for op in page if op["kind"] == "text"}
        pdf_page = [data for header, data in pdf_streams(export.build_pdf(self.content))
                    if b"/Image" not in header][1]
        for rule, boundary in zip(rules, (2, 3), strict=True):
            self.assertEqual(rule["x"], export.MARGIN)
            self.assertGreater(rule["h"], 0)
            self.assertLess(positions[self.content["timetable"][boundary-1][1]], rule["y"])
            self.assertLess(rule["y"] + rule["h"], positions[self.content["timetable"][boundary][1]])
            pdf_y = export.HEIGHT - rule["y"] - rule["h"]
            rect = f'{export.MARGIN:.2f} {pdf_y:.2f} {export.CONTENT:.2f} {rule["h"]:.2f} re f'
            self.assertIn(rect.encode(), pdf_page)

        with zipfile.ZipFile(io.BytesIO(export.build_docx(self.content))) as archive:
            root = ET.fromstring(archive.read("word/document.xml"))
        rows = root.findall(".//{*}tbl")[1].findall("./{*}tr")
        borders = [len(row.findall("./{*}tc/{*}tcPr/{*}tcBorders/{*}top")) for row in rows]
        self.assertEqual(borders, [0, 0, 0, 3, 3, 0])  # Header, two core, one elective, two other.

    def test_word_is_editable_and_uses_the_same_assets(self):
        self.content["contact"] = "A < B & C"
        self.content["events"][0][1] = "1 May 2027, 12:00 to\n7 May 2027, 12:00"
        with zipfile.ZipFile(io.BytesIO(export.build_docx(self.content))) as archive:
            self.assertIsNone(archive.testzip())
            for name in archive.namelist():
                if name.endswith((".rels", ".xml")):
                    ET.fromstring(archive.read(name))
            root = ET.fromstring(archive.read("word/document.xml"))
            self.assertEqual(len(root.findall(".//{*}tbl")), 3)
            self.assertEqual(len(root.findall(".//{*}pageBreakBefore")), 1)
            self.assertTrue(root.findall(".//{*}vMerge"))
            # Exact line heights clip the top of the QR and letterhead in Word.
            images = [p for p in root.iter(f"{{{export._W}}}p") if p.find(".//{*}drawing") is not None]
            self.assertEqual(len(images), 3)
            for p in images:
                self.assertEqual(p.find("./{*}pPr/{*}spacing").get(f"{{{export._W}}}lineRule"), "atLeast")
            self.assertEqual(root.find(".//{*}hyperlink").get(f"{{{export._R}}}id"), "portal")
            self.assertIn("A < B & C", list(root.itertext()))
            self.assertIn("7 May 2027, 12:00", list(root.itertext()))
            self.assertIn("Draft for review", archive.read("word/footer.xml").decode())
            self.assertIn(export.PORTAL, archive.read("word/_rels/document.xml.rels").decode())
            for key, uri in export.build_preview(self.content)["assets"].items():
                self.assertEqual(archive.read(f"word/media/{key}.png"), base64.b64decode(uri.split(",")[1]))

    def test_final_has_no_draft_labels(self):
        self.content["draft"] = False
        preview = export.build_preview(self.content)
        for page in preview["pages"]:
            self.assertNotIn("Draft for review", [op.get("text") for op in page])
        with zipfile.ZipFile(io.BytesIO(export.build_docx(self.content))) as archive:
            self.assertNotIn(b"Draft", archive.read("word/footer.xml"))

    def test_explicit_glyph_warning_preserves_editable_word(self):
        self.content["contact"] = "陳老師"
        self.assertIn("陳", export.build_preview(self.content)["pdfIssue"])
        with self.assertRaisesRegex(ValueError, "print font"):
            export.build_pdf(self.content)
        with zipfile.ZipFile(io.BytesIO(export.build_docx(self.content))) as archive:
            self.assertIn("陳老師", archive.read("word/document.xml").decode())

    def test_long_copy_fits_without_losing_rows_or_subject_spacing(self):
        self.content["events"].extend([
            [f"Meeting {i}", "2 Nov 2026, 15:00", "Discuss subject preferences with your class teacher before submission."]
            for i in range(8)
        ])
        self.content["timetable"].extend([
            ["Other learning experiences", f"Extra class {i}", "1"] for i in range(15)
        ])
        self.content["contact"] = "x" * 200
        preview = export.build_preview(self.content)
        self.assertFalse(preview["issues"])
        for page in preview["pages"]:
            body = [op for op in page if op["y"] < 800]
            self.assertTrue(all(op["y"] + op.get("h", 0) <= export.BOTTOM for op in body))
            self.assertTrue(all(op["size"] >= 9 for op in body if op["kind"] == "text"))
        first, second = [[op["text"] for op in page if op["kind"] == "text"] for page in preview["pages"]]
        self.assertIn("Meeting 7", first)
        self.assertIn("Extra class 14", second)
        self.assertTrue(any(line.startswith("X2   Physics") for line in second))
        self.assertEqual("".join(line for line in second if line.startswith("xx")), self.content["contact"])
        self.assertEqual(export.build_pdf(self.content).count(b"/Type /Page "), 2)
        with zipfile.ZipFile(io.BytesIO(export.build_docx(self.content))) as archive:
            self.assertIn(b"Meeting 7", archive.read("word/document.xml"))
            self.assertIn(b"Extra class 14", archive.read("word/document.xml"))

    def test_too_much_content_never_silently_truncated(self):
        self.content["events"] *= 4
        self.content["timetable"] *= 3
        preview = export.build_preview(self.content)
        self.assertTrue(preview["overflow"])
        self.assertEqual(len(preview["issues"]), 2)
        for build in (export.build_pdf, export.build_docx):
            with self.assertRaisesRegex(ValueError, "too long"):
                build(self.content)

#!/usr/bin/env python3
"""Tests for tools/imagewriter.py. The capture test needs Linux or WSL."""

import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
import zlib
from pathlib import Path

TOOL = Path(__file__).resolve().parent.parent / "tools" / "imagewriter.py"
sys.path.insert(0, str(TOOL.parent))
import imagewriter as iw  # noqa: E402

GAP = iw.TOP_GAP
# What Lisa OS sends around a page: CANs, setup, then a reset at the end.
OPEN = b"\x18" * 200 + b"\x1bE\x1bT16\x1bf\x1b>\x0f\x1b\"\x1bY\x1bo"
CLOSE = b"\x1bf\x1bT24\x1bc"
# Two 8-byte fast graphics groups at dot 160, including command bytes as data.
BAND = b"\x1bP\x0f\x1b<\x1bF0160\x1bg002\x01\x80\x1bc\x0a\x0c\x18\x00" + b"\xff" * 8


def printed(data):
    printer = iw.ImageWriter()
    printer.feed(data)
    return printer


def pixels(printer, row):
    bits = printer.rows.get(row, 0)
    return {n for n in range(bits.bit_length()) if bits >> n & 1}


class Interpreter(unittest.TestCase):
    def test_wire_order_and_position(self):
        p = printed(b"\x1bP\x1bF0160\x1bG0001\x01")
        # One inch from the line start at 160 dpi, a 3/480 inch wide dot.
        x = iw.LEFT + 480
        self.assertEqual(sorted(p.rows), [GAP, GAP + 1])
        self.assertEqual(pixels(p, GAP), {x, x + 1, x + 2})
        p = printed(b"\x1bP\x1bG0001\x80")
        self.assertEqual(sorted(p.rows), [GAP + 14, GAP + 15])

    def test_graphics_data_is_not_parsed_as_commands(self):
        p = printed(BAND)
        self.assertEqual((p.resets, p.y, p.unknown), (0, GAP, {}))
        self.assertAlmostEqual(p.x, 176 / 160)

    def test_line_feeds(self):
        p = printed(b"\x1bT99\n\n\x1br\x1bT72\n\x1bf\x1bT24\n")
        self.assertEqual(p.y, GAP + 198 - 72 + 24)
        p = printed(b"\x1bP\x1bF0100\n")
        self.assertEqual(p.x, 0)

    def test_repeat_wide_and_leading_spaces(self):
        p = printed(b"\x0e\x1bE\x1bV  10\xff")
        self.assertAlmostEqual(p.x, 20 / 96)

    def test_text(self):
        p = printed(b"\x1bN\x1b!Hi\x1b\"\r\nx\x1bR003-")
        self.assertEqual("".join(t[3] for t in p.text), "Hix---")
        self.assertAlmostEqual(p.text[1][0], 0.1)
        self.assertEqual([t[4] for t in p.text[:3]], [True, True, False])

    def test_unknown_codes_are_reported(self):
        self.assertEqual(printed(b"\x1b~\x05").unknown,
                         {"ESC '~'": 1, "$05": 1})

    def test_split_feeding_matches(self):
        whole, split = printed(OPEN + BAND + CLOSE), iw.ImageWriter()
        for value in OPEN + BAND + CLOSE:
            split.feed(bytes((value,)))
        self.assertEqual(whole.rows, split.rows)


class Pages(unittest.TestCase):
    def test_leading_sheet_is_dropped(self):
        # Feed a sheet, back up 48/144 inch into the gap, then print.
        feed = b"\x1bT99" + b"\n" * 16 + b"\x1br\x1bT72\n\x1bf\x1bT24\n"
        p = printed(OPEN + feed + BAND + CLOSE)
        self.assertEqual(p.pages(), [1584])
        self.assertEqual(p.pages(keep_blank=True), [0, 1584])
        self.assertEqual(min(p.rows) - 1584, GAP - 48)

    def test_two_pages_and_form_feed(self):
        self.assertEqual(printed(BAND + b"\x0c" + BAND).pages(), [0, 1584])

    def test_nothing_printed(self):
        self.assertEqual(printed(OPEN + CLOSE).pages(), [])


class Output(unittest.TestCase):
    def test_raster_and_png(self):
        p = printed(b"\x1bP\x1bG0001\x01")
        rows = iw.raster(p, 0, 4080)
        self.assertEqual(len(rows), 1584)
        self.assertEqual(rows[GAP][iw.LEFT // 8], 0xe0)
        data = iw.png(rows, 4080)
        body = data[data.index(b"IDAT") + 4:]
        self.assertEqual(len(zlib.decompressobj().decompress(body)),
                         5280 * 511)

    def test_pdf_offsets(self):
        p = printed(BAND + b"\x0c(A)" + BAND)
        data = iw.pdf(p, p.pages(), 4080)
        self.assertIn(b"/Count 2", data)
        start = int(re.search(rb"startxref\n(\d+)", data)[1])
        self.assertTrue(data[start:].startswith(b"xref"))
        for n, m in enumerate(re.finditer(rb"(\d{10}) 00000 n", data), 1):
            self.assertTrue(data[int(m[1]):].startswith(b"%d 0 obj" % n))


@unittest.skipUnless(sys.platform == "linux", "needs a Linux pty")
class Capture(unittest.TestCase):
    def test_jobs_are_split_and_saved(self):
        master, slave = os.openpty()
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder)
            run = subprocess.Popen(
                [sys.executable, str(TOOL), "capture", "--any-core", "--port",
                 os.ttyname(slave), "-o", folder, "--idle", "1"],
                stdout=subprocess.PIPE, text=True)
            run.stdout.readline()
            time.sleep(1)
            first, second = OPEN + BAND + CLOSE, OPEN + BAND
            os.write(master, first + second)  # the second has no reset
            deadline = time.time() + 15
            while len(list(out.glob("*.pdf"))) < 2 and time.time() < deadline:
                time.sleep(0.2)
            os.write(master, OPEN)            # nothing printed: no file
            time.sleep(0.5)
            run.terminate()
            run.communicate(timeout=10)
            saved = sorted(out.glob("*.iw"), key=lambda f: -f.stat().st_size)
            self.assertEqual([f.read_bytes() for f in saved], [first, second])
            self.assertEqual(len(list(out.iterdir())), 4)
        os.close(master)
        os.close(slave)


if __name__ == "__main__":
    unittest.main()

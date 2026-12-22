#!/usr/bin/env python3
"""Capture Lisa print jobs from the MiSTer UART and render them as PDF or PNG.

The Lisa drives an ImageWriter over its serial port. On the MiSTer, "start"
logs that data in the background and saves each job as a raw .iw file plus a
PDF. "render" converts a saved .iw file on any computer.

Only the Python standard library is used, since the MiSTer has no pip packages.
"""

import argparse
import os
import signal
import sys
import time
import zlib
from pathlib import Path


# Horizontal raster resolution. 480 is a multiple of every graphics density
# except 107, 136 and 144 dpi, which get rounded to the nearest 1/480 inch.
XRES = 480
# The paper moves in 1/144 inch steps. The print wires are 1/72 inch apart.
YRES = 144
# The 8 inch print line sits centred on 8.5 inch paper.
LEFT = XRES // 4
# Lisa OS assumes the head rests this far below the top edge of the sheet
# (cCiGap144ths in its printer driver).
TOP_GAP = 80

DENSITY = {
    "n": 72, "N": 80, "E": 96, "e": 107,
    "q": 120, "Q": 136, "p": 144, "P": 160,
}
# Codes that take a fixed number of parameter bytes and don't affect output.
SKIPPED = {
    "D": 2, "Z": 2, "H": 4, "K": 1, "a": 1, "l": 1, "s": 1,
}
# Codes without parameters that don't affect output.
IGNORED = set("<>oOvu0mM$'*+-&cxyzwW")

DEFAULT_OUT = "/media/fat/games/Apple-Lisa/Printouts"
CORENAME = Path("/tmp/CORENAME")
PIDFILE = Path("/tmp/imagewriter.pid")


class ImageWriter:
    """Interpret an ImageWriter byte stream, fed in pieces of any size."""

    def __init__(self):
        self.rows = {}      # 1/144 inch row -> bit mask, bit 0 at the left
        self.text = []      # (x, y, width, char, bold, underline)
        self.unknown = {}
        self.y = TOP_GAP
        self.resets = 0
        self.page_rows = 11 * YRES
        self._defaults()
        self._machine = self._run()
        next(self._machine)

    def _defaults(self):
        self.x = 0.0        # inches from the start of the print line
        self.margin = 0.0
        self.dpi = 96
        self.line = 24
        self.reverse = False
        self.wide = self.bold = self.underline = False

    @property
    def marked(self):
        return bool(self.rows or self.text)

    def feed_byte(self, value):
        self._machine.send(value)

    def feed(self, data):
        for value in data:
            self._machine.send(value)

    def _number(self, digits):
        # Leading spaces stand for zeros.
        value = 0
        for _ in range(digits):
            c = yield
            value = value * 10 + (c - 48 if 48 <= c <= 57 else 0)
        return value

    def _step(self):
        return (2 if self.wide else 1) / self.dpi

    def _column(self, bits):
        step = self._step()
        if bits:
            first = LEFT + round(self.x * XRES)
            last = max(first + 1, LEFT + round((self.x + step) * XRES))
            mask = ((1 << (last - first)) - 1) << first
            for wire in range(8):
                if bits >> wire & 1:
                    # A dot is 1/72 inch tall, so it covers two rows.
                    for row in (self.y + 2 * wire, self.y + 2 * wire + 1):
                        self.rows[row] = self.rows.get(row, 0) | mask
        self.x += step

    def _character(self, code):
        width = 8 * self._step()
        if code != 32 or self.underline:
            self.text.append((self.x, self.y, width, chr(code),
                              self.bold, self.underline))
        self.x += width

    def _line_feed(self, count=1):
        # Lisa OS sends no CR before a line feed. It expects the printer's
        # default setting, which adds one.
        self.x = self.margin
        self.y += -self.line * count if self.reverse else self.line * count

    def _note(self, name):
        self.unknown[name] = self.unknown.get(name, 0) + 1

    def _run(self):
        while True:
            c = yield
            if c == 0x1b:
                yield from self._escape()
            elif c == 0x0a:
                self._line_feed()
            elif c == 0x0d:
                self.x = self.margin
            elif c == 0x0c:
                self.x = self.margin
                page = (self.y - TOP_GAP) // self.page_rows + 1
                self.y = page * self.page_rows + TOP_GAP
            elif c == 0x08:
                self.x = max(0.0, self.x - 8 * self._step())
            elif c == 0x0e:
                self.wide = True
            elif c == 0x0f:
                self.wide = False
            elif c == 0x1f:
                # "1" to "?" feeds 1 to 15 lines.
                count = (yield) - 48
                if 0 < count < 16:
                    self._line_feed(count)
            elif c == 0x1d:
                # Vertical tab table, ended by RS.
                while (yield) != 0x1e:
                    pass
            elif 32 <= c < 127:
                self._character(c)
            elif c in (0x00, 0x11, 0x13, 0x18):
                # NUL, select, deselect, and CAN. Lisa OS opens each job with
                # a run of CANs to clear out an interrupted graphics command.
                pass
            else:
                self._note(f"${c:02X}")

    def _escape(self):
        k = chr((yield))
        if k in DENSITY:
            self.dpi = DENSITY[k]
        elif k == "T":
            self.line = yield from self._number(2)
        elif k == "A":
            self.line = 24
        elif k == "B":
            self.line = 18
        elif k in "fr":
            self.reverse = k == "r"
        elif k == "F":
            dots = yield from self._number(4)
            self.x = self.margin + dots / self.dpi
        elif k in "gGS":
            if k == "g":
                count = 8 * (yield from self._number(3))
            else:
                count = yield from self._number(4)
            for _ in range(count):
                self._column((yield))
        elif k == "V":
            count = yield from self._number(4)
            bits = yield
            for _ in range(count):
                self._column(bits)
        elif k == "R":
            count = yield from self._number(3)
            code = yield
            for _ in range(count):
                if 32 <= code < 127:
                    self._character(code)
                elif code == 0x0a:
                    self._line_feed()
        elif k == "L":
            columns = yield from self._number(3)
            self.margin = columns * 8 / self.dpi
        elif k in "123456":
            self.x += int(k) / self.dpi
        elif k in '!"':
            self.bold = k == "!"
        elif k in "XY":
            self.underline = k == "X"
        elif k in "()":
            # Tab stop list, ended by a full stop.
            while (yield) != 0x2e:
                pass
        elif k == "I":
            # Custom characters, ended by ^D: code, width letter, columns.
            while (yield) != 0x04:
                width = yield
                for _ in range((width & 0x1f)):
                    yield
        elif k in SKIPPED:
            for _ in range(SKIPPED[k]):
                yield
        elif k not in IGNORED:
            self._note(f"ESC {k!r}")
        if k == "c":
            self._defaults()
            self.resets += 1

    def pages(self, keep_blank=False):
        """Return (first row, has marks) for each sheet, in order.

        Lisa OS feeds a blank sheet before a page whose artwork reaches into
        the top half inch, because the head starts below it. Blank sheets are
        therefore dropped unless asked for.
        """
        used = {row // self.page_rows for row in self.rows}
        used |= {mark[1] // self.page_rows for mark in self.text}
        if not used:
            return []
        numbers = range(min(0, min(used)), max(used) + 1)
        return [n * self.page_rows for n in numbers
                if keep_blank or n in used]


def raster(printer, first, width):
    """One sheet as packed 1-bit rows, 1 = black, most significant bit left."""
    stride = (width + 7) // 8
    limit = (1 << width) - 1
    flip = bytes(int(f"{n:08b}"[::-1], 2) for n in range(256))
    out = []
    for row in range(first, first + printer.page_rows):
        bits = printer.rows.get(row, 0) & limit
        out.append(bits.to_bytes(stride, "little").translate(flip))
    return out


def png(rows, width):
    """Encode a sheet at 480 x 480 dpi, so that pixels are square."""
    def chunk(tag, body):
        crc = zlib.crc32(tag + body)
        return (len(body).to_bytes(4, "big") + tag + body
                + crc.to_bytes(4, "big"))

    height = len(rows) * XRES // YRES
    invert = bytes(255 - n for n in range(256))
    white = [b"\0" + row.translate(invert) for row in rows]
    data = b"".join(white[line * YRES // XRES] for line in range(height))
    per_metre = round(XRES / 0.0254).to_bytes(4, "big")
    header = (width.to_bytes(4, "big") + height.to_bytes(4, "big")
              + bytes((1, 0, 0, 0, 0)))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"pHYs", per_metre * 2 + b"\1")
            + chunk(b"IDAT", zlib.compress(data, 6)) + chunk(b"IEND", b""))


def pdf(printer, sheets, width, rotate=0):
    """Build a PDF with each sheet's graphics as an image and text as text."""
    objects = [b"<</Type/Catalog/Pages 2 0 R>>", b"",
               b"<</Type/Font/Subtype/Type1/BaseFont/Courier>>",
               b"<</Type/Font/Subtype/Type1/BaseFont/Courier-Bold>>"]

    def add(body, stream=None):
        if stream is not None:
            packed = zlib.compress(stream, 6)
            body = (b"<<%s/Filter/FlateDecode/Length %d>>\nstream\n%s\n"
                    b"endstream" % (body, len(packed), packed))
        objects.append(body)
        return len(objects)

    wide = width * 72 / XRES
    high = printer.page_rows * 72 / YRES
    kids = []
    for first in sheets:
        rows = raster(printer, first, width)
        image = add(b"/Type/XObject/Subtype/Image/Width %d/Height %d"
                    b"/ImageMask true/BitsPerComponent 1/Decode[1 0]"
                    % (width, len(rows)), b"".join(rows))
        ops = [f"q {wide:g} 0 0 {high:g} 0 0 cm /Im Do Q"]
        for x, y, step, char, bold, line in printer.text:
            if not first <= y < first + printer.page_rows:
                continue
            left = (LEFT / XRES + x) * 72
            # Put the baseline on the seventh wire. The next one underlines.
            base = high - (y - first + 14) * 72 / YRES
            # Courier is 0.6 em wide. Scale 10 point type to the pitch.
            scale = step * 72 / 6 * 100
            ops.append(f"BT /F{2 if bold else 1} 10 Tf {scale:.2f} Tz "
                       f"{left:.2f} {base:.2f} Td <{ord(char):02x}> Tj ET")
            if line:
                ops.append(f"{left:.2f} {base - 1.5:.2f} {step * 72:.2f} "
                           "0.6 re f")
        content = add(b"", "\n".join(ops).encode())
        turn = f"/Rotate {rotate}" if rotate else ""
        kids.append(add(
            f"<</Type/Page/Parent 2 0 R/MediaBox[0 0 {wide:g} {high:g}]{turn}"
            f"/Contents {content} 0 R/Resources<</XObject<</Im {image} 0 R>>"
            "/Font<</F1 3 0 R/F2 4 0 R>>>>>>".encode()))
    objects[1] = (b"<</Type/Pages/Count %d/Kids[%s]>>"
                  % (len(kids), b" ".join(b"%d 0 R" % k for k in kids)))

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    start = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += (b"trailer\n<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n"
            % (len(objects) + 1, start))
    return bytes(out)


def render(args):
    printer = ImageWriter()
    printer.page_rows = round(args.length * YRES)
    printer.feed(args.input.read_bytes())
    sheets = printer.pages(args.keep_blank)
    if not sheets:
        sys.exit(f"{args.input}: nothing was printed")
    if printer.unknown:
        codes = ", ".join(f"{k} x{n}" for k, n in printer.unknown.items())
        print(f"Skipped unknown codes: {codes}", file=sys.stderr)

    width = round(args.width * XRES)
    if not args.png:
        output = args.output or args.input.with_suffix(".pdf")
        output.write_bytes(pdf(printer, sheets, width, args.rotate))
        print(f"{output}: {len(sheets)} page(s)")
        return
    if printer.text:
        print("The job has draft text, which only PDF output shows",
              file=sys.stderr)
    base = args.output or args.input.with_suffix(".png")
    for number, first in enumerate(sheets, 1):
        output = base
        if len(sheets) > 1:
            output = base.with_name(f"{base.stem}-{number}{base.suffix}")
        output.write_bytes(png(raster(printer, first, width), width))
        print(output)


class Job:
    """A print job being received. Its data goes to disk as it arrives."""

    def __init__(self, directory):
        directory.mkdir(parents=True, exist_ok=True)
        # The MiSTer clock can be wrong or repeat, so never reuse a name.
        stem = time.strftime("Lisa_%Y%m%d_%H%M%S")
        self.path = directory / f"{stem}.iw"
        number = 2
        while self.path.exists() or self.part.exists():
            self.path = directory / f"{stem}_{number}.iw"
            number += 1
        self.file = open(self.part, "wb")
        self.printer = ImageWriter()

    @property
    def part(self):
        return self.path.with_suffix(".part")

    def close(self):
        self.file.close()
        if not self.printer.marked:
            self.part.unlink()
            return
        self.part.rename(self.path)
        sheets = self.printer.pages()
        output = self.path.with_suffix(".pdf")
        output.write_bytes(pdf(self.printer, sheets, round(8.5 * XRES)))
        log(f"saved {output} ({len(sheets)} page(s))")


def log(message):
    print(time.strftime("%H:%M:%S"), message, flush=True)


def lisa_running():
    try:
        return "lisa" in CORENAME.read_text().lower()
    except OSError:
        return False


def open_port(path):
    import termios
    fd = os.open(path, os.O_RDONLY | os.O_NOCTTY | os.O_NONBLOCK)
    configure(fd, termios)
    return fd


def configure(fd, termios):
    """Select 9600 8N1 raw with no echo, unless it is already set."""
    old = termios.tcgetattr(fd)
    cflag = termios.CS8 | termios.CREAD | termios.CLOCAL
    speed = termios.B9600
    # Main rewrites the settings when the core or OSD serial speed changes.
    keep = termios.CSIZE | termios.PARENB | termios.CSTOPB
    if (old[0] == 0 and old[1] == 0 and old[3] == 0
            and old[2] & keep == termios.CS8 and old[4] == old[5] == speed):
        return
    chars = list(old[6])
    chars[termios.VMIN] = 1
    chars[termios.VTIME] = 0
    termios.tcsetattr(fd, termios.TCSANOW,
                      [0, 0, cflag, 0, speed, speed, chars])


def capture(args):
    import select
    import termios

    def stop(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    fd = job = None
    last = checked = 0.0
    log(f"waiting for print jobs, saving to {args.output}")
    try:
        while True:
            now = time.monotonic()
            if now - checked >= 2 or now < checked:
                checked = now
                # Leave the port alone while another core is loaded.
                wanted = args.any_core or lisa_running()
                try:
                    if wanted and fd is None:
                        fd = open_port(args.port)
                    elif wanted:
                        configure(fd, termios)
                except (OSError, termios.error) as error:
                    log(f"{args.port}: {error}")
                    wanted = False
                if not wanted and fd is not None:
                    os.close(fd)
                    fd = None
            if job and now - last > args.idle:
                job.close()
                job = None
            if fd is None:
                time.sleep(1)
                continue
            if not select.select([fd], [], [], 1)[0]:
                continue
            try:
                data = os.read(fd, 4096)
            except BlockingIOError:
                continue
            except OSError:
                data = b""
            if not data:
                # The port hung up, which happens as Main sets up a core.
                os.close(fd)
                fd = None
                continue
            last = time.monotonic()
            for value in data:
                if job is None:
                    job = Job(args.output)
                    log("receiving")
                job.file.write(bytes((value,)))
                resets = job.printer.resets
                job.printer.feed_byte(value)
                # Lisa OS resets the printer as the last step of a job.
                if job.printer.resets > resets and job.printer.marked:
                    job.close()
                    job = None
            if job:
                job.file.flush()
    except KeyboardInterrupt:
        pass
    finally:
        if job:
            job.close()
        if fd is not None:
            os.close(fd)
        log("stopped")


def running_pid():
    """The background capture's process id, or None."""
    try:
        pid = int(PIDFILE.read_text())
        command = Path(f"/proc/{pid}/cmdline").read_bytes()
    except (OSError, ValueError):
        return None
    return pid if b"imagewriter" in command else None


def start(args):
    if running_pid():
        print("Lisa printer capture is already on")
        return
    args.output.mkdir(parents=True, exist_ok=True)
    print("Lisa printer capture is ON")
    print(f"Printouts go to {args.output}", flush=True)
    if os.fork():
        return
    os.setsid()
    if os.fork():
        os._exit(0)
    PIDFILE.write_text(str(os.getpid()))
    null = os.open(os.devnull, os.O_RDONLY)
    out = os.open("/tmp/imagewriter.log",
                  os.O_WRONLY | os.O_CREAT | os.O_APPEND)
    os.dup2(null, 0)
    os.dup2(out, 1)
    os.dup2(out, 2)
    capture(args)
    PIDFILE.unlink()


def stop(args):
    pid = running_pid()
    if pid:
        os.kill(pid, signal.SIGTERM)
    print("Lisa printer capture is OFF")


def toggle(args):
    (stop if running_pid() else start)(args)


def status(args):
    print("Lisa printer capture is", "ON" if running_pid() else "OFF")


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)

    p = commands.add_parser("render", help="convert a saved job to PDF or PNG")
    p.add_argument("input", type=Path)
    p.add_argument("-o", "--output", type=Path)
    p.add_argument("--png", action="store_true",
                   help="write one PNG per page instead of a PDF")
    p.add_argument("--rotate", type=int, choices=(0, 90, 180, 270), default=0,
                   help="turn PDF pages clockwise, for landscape jobs")
    p.add_argument("--width", type=float, default=8.5, help="paper, inches")
    p.add_argument("--length", type=float, default=11, help="paper, inches")
    p.add_argument("--keep-blank", action="store_true",
                   help="keep the blank sheets that Lisa OS feeds")
    p.set_defaults(run=render)

    for name, run, text in (
            ("start", start, "capture in the background on the MiSTer"),
            ("toggle", toggle, "start the background capture, or stop it"),
            ("capture", capture, "capture in the foreground")):
        p = commands.add_parser(name, help=text)
        p.add_argument("-o", "--output", type=Path, default=Path(DEFAULT_OUT))
        p.add_argument("--port", default="/dev/ttyS1")
        p.add_argument("--idle", type=float, default=60,
                       help="end a job without a final reset after this many "
                            "seconds of silence (default 60)")
        p.add_argument("--any-core", action="store_true",
                       help="capture even if the Lisa core is not running")
        p.set_defaults(run=run)

    commands.add_parser("stop", help="stop the background capture"
                        ).set_defaults(run=stop)
    commands.add_parser("status", help="show whether capture is running"
                        ).set_defaults(run=status)
    args = parser.parse_args()
    args.run(args)


if __name__ == "__main__":
    main()

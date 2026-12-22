# Printing

Lisa OS can print to an ImageWriter / Dot Matrix Printer on **Serial A**. A script on the MiSTer receives the print data and saves each job as a PDF. It works with the current core and needs no extra hardware.

## Set up

1. Copy `tools/imagewriter.py` and `tools/Lisa_Printer.sh` to `/media/fat/Scripts` on the MiSTer.
2. In the Lisa core's OSD, set **UART mode** to None and **Serial speed** to 9600.
3. In the Lisa's **Preferences**, connect an ImageWriter / Dot Matrix Printer to **Serial A**.

## Print

1. Run **Lisa_Printer** from the MiSTer Scripts menu to turn capture on. Run it again to turn it off. It also stops when the MiSTer restarts.
2. Print from the Lisa as usual. A page can take a minute or more, since the Lisa sends it at 9600 baud.
3. Find the result in `games/Apple-Lisa/Printouts`. Each job has a `.pdf` and an `.iw` file with the original printer data.

Lisa OS marks the end of a job, so its PDF appears as soon as it finishes. Data from other software is saved after 60 seconds of silence, or when capture is turned off.

Capture records everything the Lisa sends over serial, so turn it off before using LisaTerminal or another serial program. It leaves the port alone while other cores are running.

## Convert a job yourself

`imagewriter.py` also runs on any computer with Python 3 and converts a saved `.iw` file:

```
python3 tools/imagewriter.py render job.iw
python3 tools/imagewriter.py render --png job.iw
python3 tools/imagewriter.py render --rotate 90 job.iw
```

`--png` writes one image per page. `--rotate` turns the PDF pages of a landscape job; use 90 or 270. `--width` and `--length` set another paper size in inches. `--keep-blank` keeps blank sheets, which are normally dropped because Lisa OS feeds one before a page whose artwork reaches into the top half inch.

## Limits

- Tested on hardware with a portrait LisaDraw page from Lisa OS on Serial A. Landscape, other print qualities, multi-page jobs and MacWorks have not been tried.
- Use Serial A. Lisa OS checks the printer-ready signal differently on Serial B, and the core may leave it waiting there.
- Text sent as characters instead of graphics is drawn in Courier at the right pitch, in the PDF only. Custom characters, proportional spacing and accented letters are not reproduced.
- Daisy wheel and parallel printers are not supported.

#!/bin/bash
# Turn Lisa print capture on or off from the MiSTer Scripts menu.
# Keep imagewriter.py in the same folder.
exec python3 "$(dirname "$0")/imagewriter.py" toggle

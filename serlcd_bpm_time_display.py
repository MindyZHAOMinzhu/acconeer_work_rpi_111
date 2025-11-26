#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import argparse
import csv
import os
import sys
import time
from collections import deque

try:
    from qwiic_serlcd import QwiicSerlcd
except Exception:
    QwiicSerlcd = None


def read_latest_with_time(path: str):
    """
    Return (latest_time_hms, latest_bpm_str) where latest_bpm_str is the most recent
    non-empty BPM from the CSV (strict-missing). If no non-empty BPM yet, returns ("", "").
    """
    if not os.path.exists(path) or os.path.getsize(path) == 0:
        return ("", "")

    tail = deque(maxlen=1000)  # small tail window
    with open(path, "r", newline="") as f:
        for line in f:
            tail.append(line)

    header_seen = False
    latest_time = ""
    latest_bpm = ""

    reader = csv.reader(tail)
    for row in reader:
        if not row:
            continue
        if not header_seen and len(row) >= 2 and row[0] == "time_hms" and row[1] == "unix_s":
            header_seen = True
            continue

        # Expected row: time_hms, unix_s, bpm, win30_bpm, note
        if len(row) < 3:
            continue

        time_hms = row[0].strip()
        bpm_str  = row[2].strip()

        if bpm_str != "":
            latest_time = time_hms
            latest_bpm  = bpm_str

    return (latest_time, latest_bpm)


class SerLCD:
    """Wrapper around SparkFun serLCD with stdout fallback."""
    def __init__(self, i2c_address=0x72):
        self.to_stdout = False
        self.ok = False

        if QwiicSerlcd is None:
            self.to_stdout = True
            print("[serLCD] qwiic_serlcd not found — printing to stdout instead.")
            return

        try:
            self.lcd = QwiicSerlcd(address=i2c_address, i2c_driver=None)
            self.lcd.begin()
            try:
                self.lcd.setBacklight(255, 255, 255)
            except Exception:
                pass
            self.clear()
            self.ok = True
        except Exception as e:
            print(f"[serLCD] init failed: {e} — using stdout.", file=sys.stderr)
            self.to_stdout = True

    def clear(self):
        if self.to_stdout:
            return
        try:
            if hasattr(self.lcd, "clear"):
                self.lcd.clear()
            elif hasattr(self.lcd, "clearScreen"):
                self.lcd.clearScreen()
            else:
                self.lcd.print("")
        except Exception:
            pass

    def set_cursor(self, col: int, row: int):
        if self.to_stdout:
            return
        try:
            if hasattr(self.lcd, "setCursor"):
                self.lcd.setCursor(col, row)
            elif hasattr(self.lcd, "set_cursor"):
                self.lcd.set_cursor(col, row)
        except Exception:
            pass

    def print_lines(self, line1: str, line2: str = ""):
        if self.to_stdout:
            print(f"LCD[1]: {line1}")
            if line2:
                print(f"LCD[2]: {line2}")
            return

        try:
            self.clear()
            self.set_cursor(0, 0)
            self.lcd.print(line1[:16])
            self.set_cursor(0, 1)
            self.lcd.print(line2[:16])
        except Exception as e:
            print(f"[serLCD] print failed: {e}", file=sys.stderr)


def main():
    ap = argparse.ArgumentParser("Show latest radar BPM with its time on serLCD.")
    ap.add_argument("--csv", required=True, help="Path to radar CSV (strict-missing bpm).")
    ap.add_argument("--interval", type=int, default=10, help="Refresh interval seconds (default 10)")
    ap.add_argument("--addr", type=lambda x: int(x, 0), default=0x72, help="I2C address, e.g., 0x72")
    args = ap.parse_args()

    lcd = SerLCD(i2c_address=args.addr)

    last_key = None
    print(f"[serLCD] Reading: {args.csv}")
    print(f"[serLCD] Refresh every {args.interval}s. Ctrl+C to stop.")

    try:
        while True:
            t_hms, bpm = read_latest_with_time(args.csv)
            if bpm == "":
                line1 = "BPM: --"
                line2 = "TIME --:--:--"
                key = ("--", "")
            else:
                line1 = f"BPM: {bpm}"
                line2 = f"TIME {t_hms}"
                key = (bpm, t_hms)

            if key != last_key:
                lcd.print_lines(line1, line2)
                last_key = key

            time.sleep(args.interval)

    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()

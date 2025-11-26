import time
import csv
import argparse
from datetime import datetime, timedelta
from gdx import gdx


def record_belt_breathing_rate(csv_filename='belt_breathing_log.csv',
                               duration_s=300,
                               sample_interval_s=5,
                               window_size_s=15):
    g = gdx.gdx()
    print("Opening GDX‑RB...")
    
    try:
        g.open(connection='usb')  # usb or ble for Bluetooth
        print("GDX‑RB opened successfully.")
    except Exception as e:
        print(f"Error opening GDX: {e}")
        return
    
    g.select_sensors([2])     # 1- Force; 2- respiratory rate - bpm
    g.start(period=1000)      # 1000ms = 1 second

    with open(csv_filename, 'w', newline='') as f:
        writer = csv.writer(f)
        writer.writerow([
            'unix_s', 'time_hms', 'bpm',
            'is_new_value',
            'window_start', 'window_end'
        ])

        last_bpm = None
        start_time = time.time()
        window_start = None
        window_end = None
        
        print("Starting data collection...")
        k = 0
        try:
            while time.time() - start_time < duration_s:
                now = round(time.time())
                # now = time.time() [no use]
                human_time = datetime.fromtimestamp(now).strftime("%H:%M:%S")
                data = g.read()

                if data is not None:
                    bpm = data[0]
                    is_new = (bpm != last_bpm)
                    if is_new:
                        window_end = datetime.fromtimestamp(now)
                        window_start = window_end - timedelta(seconds=window_size_s)
                        last_bpm = bpm

                    writer.writerow([
                        now,
                        human_time,
                        f"{bpm:.2f}",
                        is_new,
                        window_start.strftime("%H:%M:%S") if window_start else '',
                        window_end.strftime("%H:%M:%S") if window_end else ''
                    ])
                    f.flush()
                else:
                    print(f"{human_time}: No data returned")

                k += 1
                next_tick = start_time + k * sample_interval_s
                time.sleep(max(0, next_tick - time.time()))
                
                
        except KeyboardInterrupt:
            print("Data collection stopped by user.")
        finally:
            print("Stopping and closing GDX...")
            g.stop()
            g.close()
            print(f"Saved data to {csv_filename}")


def parse_args():
    parser = argparse.ArgumentParser(
        description="Record GDX-RB breathing rate to CSV"
    )
    parser.add_argument(
        "--out", "-o",
        dest="csv_filename",
        default=None,
        help="Output CSV filename (e.g., belt_log.csv)"
    )
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    # automatic naming
    if args.csv_filename is None:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        args.csv_filename = f"belt_log_{ts}.csv"

    record_belt_breathing_rate(
        csv_filename=args.csv_filename,
        duration_s=300,
        sample_interval_s=1,
        window_size_s=30
    )

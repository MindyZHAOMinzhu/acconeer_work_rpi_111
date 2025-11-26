''' 
Simple starter program that uses the gdx functions to collect data from a Go Direct device 
connected via USB. 

When using gdx.open(), note it has two arguments that can be set. They are 'connection' 
and 'device_to_open'. Here are some ways to configure gdx.open() for a USB connection:

gdx.open(connection='usb')
            When the 'device_to_open' argument is left blank, the function finds all available 
            Go Direct devices connected via USB. If only one device is found it will
            automatically connect to that device. If more than one device is found it prints 
            the list to the terminal, and prompts the user to select the device to connect.

gdx.open(connection='usb', device_to_open='GDX-FOR 071000U9')
            Use your device's name as the argument. The function will search for a 
            USB device with this name. If found it will connect it. If connecting to 
            multiple devices separate the names with a comma, such as,
            device_to_open='GDX-FOR 071000U9, GDX-HD 151000C1'

Tip: Skip the prompts to select the sensors and period by entering arguments in the functions.

Example 1, collect data from sensor 1 at a period of 1000ms using:
gdx.select_sensors([1])
gdx.start(1000)

Example 2, collect data from sensors 1, 2 and 3 at a period of 100ms using:
gdx.select_sensors([1,2,3])
gdx.start(100)
'''

# from gdx import gdx
# import time
# from datetime import datetime, timedelta
# gdx = gdx.gdx()


# gdx.open(connection='usb')
# gdx.select_sensors([2])
# gdx.start(1000) 


import time
import csv
from datetime import datetime, timedelta

from gdx import gdx

def record_belt_breathing_rate(csv_filename='belt_breathing_log0827.csv',
                               duration_s=300,
                               sample_interval_s=5,
                               window_size_s=15):
    g = gdx.gdx()
    print("Opening GDX‑RB...")
    try:
        g.open(connection='usb')  # usb or bme for Bluetooth
        print("GDX‑RB opened successfully.")
    except Exception as e:
        print(f"Error opening GDX: {e}")
        return
    
    g.select_sensors([2])     # 1- Force; 2- respiratory rate - bpm
    g.start(period=1000)     # 1000ms = 1 second

    with open(csv_filename, 'w', newline='') as f:
        writer = csv.writer(f)
        writer.writerow([
            'timestamp', 'datetime', 'bpm',
            'is_new_value',
            'window_start', 'window_end'
        ])

        last_bpm = None
        start_time = time.time()
        
        print("Starting data collection...")

        try:
            while time.time() - start_time < duration_s:
                now = time.time()
                now = round(now)
                # 格式化输出
                human_time = datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M:%S")
                data = g.read()

                if data is not None:
                    bpm = data[0]
                    is_new = (bpm != last_bpm)
                    if is_new:
                        window_end = datetime.fromtimestamp(now)
                        window_start = window_end - timedelta(seconds=window_size_s)
                        last_bpm = bpm
                    # 否则沿用上次窗口
                    writer.writerow([
                        now,
                        human_time,
                        bpm,
                        is_new,
                        window_start.strftime("%Y-%m-%d %H:%M:%S") if last_bpm is not None else '',
                        window_end.strftime("%Y-%m-%d %H:%M:%S") if last_bpm is not None else ''
                    ])
                    f.flush()
                else:
                    print(f"{human_time}: No data returned")

                time.sleep(sample_interval_s)
        except KeyboardInterrupt:
            print("Data collection stopped by user.")
        finally:
            print("Stopping and closing GDX...")
            g.stop()
            g.close()
            print(f"Saved data to {csv_filename}")

record_belt_breathing_rate(csv_filename='belt_breathing_log_v1.csv',
                               duration_s=100,
                               sample_interval_s=1,
                               window_size_s=30)

# column_headers= gdx.enabled_sensor_info()   # returns a string with sensor description and units
# print('\n')
# print(column_headers)


# 0807 NEW
# try:
#     prev = None
#     for i in range(1000):
#         data = gdx.read()
#         if data[0] is not None and not isinstance(data[0], float):
#             continue
#         if data[0] is not None and not (isinstance(data[0], float) and str(data[0]) == 'nan'):
#             if data[0] != prev:
#                 print(f"[{i}] New respiration rate: {data[0]}")
#                 prev = data[0]
#         time.sleep(0.1)  # 配合你的 sampling period
# finally:
#     gdx.stop()
#     gdx.close()

# for i in range(0,5):
#     measurements = gdx.read()
#     if measurements == None: 
#         break 
#     print(measurements)

# gdx.stop()
# gdx.close()
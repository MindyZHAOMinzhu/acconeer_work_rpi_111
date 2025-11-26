# ~/acconeer_work/a111_min_connect.py
from acconeer.exptool.a111._clients.reg.client import RegBaseClient

client = RegBaseClient(
    link="spi",
    # 下面两个参数名随 exptool 版本略有差异：尝试其一
    device="/dev/spidev0.0",   # 若报 unexpected kw，用下一行替换
    # spi_device="/dev/spidev0.0",
    en_pin=27,
    int_pin=25,
)

info = client.connect()
print("Connected. System info:", info)
client.disconnect()

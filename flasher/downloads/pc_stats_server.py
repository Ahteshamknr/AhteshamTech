from flask import Flask, jsonify
import psutil
import time

app = Flask(__name__)

boot_time = time.time()

last_net = psutil.net_io_counters()
last_time = time.time()

upload_speed = 0
download_speed = 0

@app.route("/stats")
def stats():

    global last_net
    global last_time
    global upload_speed
    global download_speed

    now = time.time()

    current = psutil.net_io_counters()

    elapsed = now - last_time

    upload_speed = (
        current.bytes_sent -
        last_net.bytes_sent
    ) / elapsed / 1024 / 1024

    download_speed = (
        current.bytes_recv -
        last_net.bytes_recv
    ) / elapsed / 1024 / 1024

    last_net = current
    last_time = now

    cpu = psutil.cpu_percent(interval=0.3)

    ram = psutil.virtual_memory().percent

    disk = psutil.disk_usage('/').percent

    uptime = int(time.time() - boot_time)

    return jsonify({
        "cpu": round(cpu,1),
        "ram": round(ram,1),
        "disk": round(disk,1),
        "up": round(upload_speed,2),
        "down": round(download_speed,2),
        "uptime": uptime
    })

app.run(
    host="0.0.0.0",
    port=5000
)
"""Publish synthetic RTSP and multipart MJPEG on the private Compose network."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import subprocess
import time

FF = ["ffmpeg", "-nostdin", "-loglevel", "error", "-re", "-f", "lavfi",
      "-i", "testsrc2=size=640x480:rate=15"]


class Camera(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=ffmpeg")
        self.end_headers()
        with subprocess.Popen(FF + ["-f", "mpjpeg", "-"], stdout=subprocess.PIPE) as encoder:
            try:
                while data := encoder.stdout.read(8192):
                    self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                encoder.kill()


for _ in range(15):
    publisher = subprocess.Popen(FF + [
        "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency", "-g", "15",
        "-f", "rtsp", "-rtsp_transport", "tcp", "rtsp://rtsp:8554/camera",
    ])
    time.sleep(1)
    if publisher.poll() is None:
        break
else:
    raise RuntimeError("RTSP fixture failed to start")
try:
    ThreadingHTTPServer(("0.0.0.0", 8080), Camera).serve_forever()
finally:
    publisher.kill()
    publisher.wait()

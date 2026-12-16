"""Inside the networkless container, expose the job's sole HTTP socket on loopback."""
import select
import socket
import socketserver
import subprocess
import sys
import threading


class Relay(socketserver.BaseRequestHandler):
    def handle(self):
        with socket.socket(socket.AF_UNIX) as gateway:
            gateway.connect("/run/whitebox.sock")
            peers = {self.request: gateway, gateway: self.request}
            try:
                while True:
                    for src in select.select(list(peers), [], [])[0]:
                        block = src.recv(65536)
                        if not block:
                            return
                        peers[src].sendall(block)
            except (BrokenPipeError, ConnectionResetError):
                return


if __name__ == "__main__":
    with socketserver.ThreadingTCPServer(("127.0.0.1", 9999), Relay) as listener:
        listener.daemon_threads = True
        threading.Thread(target=listener.serve_forever, daemon=True).start()
        raise SystemExit(subprocess.call(sys.argv[1:]))

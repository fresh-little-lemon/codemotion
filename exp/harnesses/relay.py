"""Inside the networkless container, expose the job's sole HTTP socket on loopback."""
import select
import socket
import socketserver
import subprocess
import sys
import threading


class Relay(socketserver.BaseRequestHandler):
    @staticmethod
    def finish_response(gateway):
        # Codex closes as soon as it gets response.completed. Let capture read
        # the final HTTP chunk before it sees a disconnect. An idle socket may
        # instead be a keep-alive connection whose peer has no data left.
        while select.select([gateway], [], [], 2)[0] and gateway.recv(65536):
            pass

    def handle(self):
        with socket.socket(socket.AF_UNIX) as gateway:
            gateway.connect("/run/whitebox.sock")
            peers = {self.request: gateway, gateway: self.request}
            try:
                while True:
                    readable = select.select(list(peers), [], [], 1)[0]
                    if not readable and self.server.finished.is_set():
                        return
                    for src in readable:
                        block = src.recv(65536)
                        if not block:
                            if src is self.request:
                                self.finish_response(gateway)
                            return
                        peers[src].sendall(block)
            except (BrokenPipeError, ConnectionResetError):
                # Bun may reset its socket as soon as the terminal SSE arrives.
                # Drain the upstream HTTP trailer for resets as well as EOF.
                try:
                    self.finish_response(gateway)
                except (BrokenPipeError, ConnectionResetError):
                    pass


if __name__ == "__main__":
    with socketserver.ThreadingTCPServer(("127.0.0.1", 9999), Relay) as listener:
        # The CLI can exit just after [DONE], before the HTTP trailer. Let
        # server_close join the relay workers instead of abandoning their sockets.
        listener.finished = threading.Event()
        threading.Thread(target=listener.serve_forever, daemon=True).start()
        try:
            raise SystemExit(subprocess.call(sys.argv[1:]))
        finally:
            listener.finished.set()
            listener.shutdown()

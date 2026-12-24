#!/usr/bin/env python3
"""Serve on a port, or exit 75 if something else already has it (incident 1).

Pair it with fixes/service.example so systemd does not restart into the same failure.
"""
import errno
import http.server
import sys

PORT_IN_USE = 75  # EX_TEMPFAIL. Listed in RestartPreventExitStatus.


def main(port):
    try:
        server = http.server.ThreadingHTTPServer(("127.0.0.1", port), http.server.BaseHTTPRequestHandler)
    except OSError as error:
        if error.errno != errno.EADDRINUSE:
            raise
        print(f"Port {port} is already in use. Another copy is probably running.", file=sys.stderr)
        sys.exit(PORT_IN_USE)
    print(f"Listening on 127.0.0.1:{server.server_port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 8800)

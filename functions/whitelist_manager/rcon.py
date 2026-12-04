"""Minimal Source RCON protocol client (used for Minecraft's `whitelist add/remove`).

No third-party dependency exists in the runtime for this, and the protocol is
small enough that hand-rolling it avoids pulling in a package for ~80 lines
of socket framing. Spec: https://developer.valvesoftware.com/wiki/Source_RCON_Protocol
"""
import socket
import struct

_SERVERDATA_AUTH = 3
_SERVERDATA_EXECCOMMAND = 2


class RconError(Exception):
    pass


class RconClient:
    def __init__(self, host, port, password, timeout=5):
        self._sock = socket.create_connection((host, port), timeout=timeout)
        self._request_id = 0
        self._authenticate(password)

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.close()

    def close(self):
        self._sock.close()

    def command(self, cmd):
        self._send_packet(_SERVERDATA_EXECCOMMAND, cmd)
        _, _, payload = self._read_packet()
        return payload

    def _authenticate(self, password):
        sent_id = self._send_packet(_SERVERDATA_AUTH, password)
        req_id, _, _ = self._read_packet()
        if req_id == -1:
            # Some servers send an empty SERVERDATA_RESPONSE_VALUE before the
            # real auth response packet — read one more before giving up.
            req_id, _, _ = self._read_packet()
        if req_id != sent_id:
            raise RconError("RCON authentication failed (bad password).")

    def _send_packet(self, packet_type, payload):
        self._request_id += 1
        body = struct.pack("<ii", self._request_id, packet_type) + payload.encode("utf-8") + b"\x00\x00"
        try:
            self._sock.sendall(struct.pack("<i", len(body)) + body)
        except OSError as e:
            raise RconError(f"Failed to reach RCON server: {e}") from e
        return self._request_id

    def _read_packet(self):
        try:
            length = struct.unpack("<i", self._recv_exact(4))[0]
            data = self._recv_exact(length)
        except OSError as e:
            raise RconError(f"Failed to reach RCON server: {e}") from e
        req_id, packet_type = struct.unpack("<ii", data[:8])
        payload = data[8:-2].decode("utf-8", errors="replace")
        return req_id, packet_type, payload

    def _recv_exact(self, n):
        buf = b""
        while len(buf) < n:
            chunk = self._sock.recv(n - len(buf))
            if not chunk:
                raise RconError("RCON connection closed unexpectedly.")
            buf += chunk
        return buf

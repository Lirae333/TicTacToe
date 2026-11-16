"""Newline-delimited JSON framing (protocol blueprint section 2).

Every message on the wire is one compact JSON object, UTF-8 encoded and
terminated by exactly one newline byte (0x0A).  TCP is a byte stream with
no message boundaries: one recv() may return part of a frame
(fragmentation), several frames (coalescing), or both.  FrameReader keeps
the unfinished tail in a buffer and only ever returns complete frames.

This module is the blueprint section 2.6 reference implementation.
"""
from __future__ import annotations

import json
import socket

DELIMITER = b"\n"           # 0x0A ends every frame
MAX_FRAME_BYTES = 4096      # largest allowed frame, including the delimiter


class FrameTooLarge(Exception):
    """MAX_FRAME_BYTES arrived without a delimiter (blueprint 2.4 rule 6)."""


def encode_frame(msg: dict) -> bytes:
    """Serialize one message dict into exactly one wire frame.

    Compact separators and no indent= guarantee the only 0x0A byte in the
    frame is the trailing delimiter (blueprint section 2.5).
    """
    frame = json.dumps(msg, separators=(",", ":")).encode("utf-8")
    frame += DELIMITER
    if len(frame) > MAX_FRAME_BYTES:
        raise FrameTooLarge(len(frame))
    return frame


def send_msg(sock: socket.socket, msg: dict) -> None:
    """Send one message; sendall() because send() may write only part."""
    sock.sendall(encode_frame(msg))


class FrameReader:
    """Accumulates recv() chunks and returns every complete frame so far."""

    def __init__(self) -> None:
        self.buffer = b""

    def feed(self, data: bytes) -> list[bytes]:
        """Add one recv() chunk; return the frames it completed (0 or more).

        Bytes after the last delimiter stay buffered until the rest of
        that frame arrives.  Returned frames have no trailing delimiter.
        """
        self.buffer += data
        lines = []
        while DELIMITER in self.buffer:
            line, _, self.buffer = self.buffer.partition(DELIMITER)
            if len(line) + 1 > MAX_FRAME_BYTES:
                raise FrameTooLarge(len(line) + 1)
            line = line.rstrip(b"\r")    # tolerate CRLF from nc/telnet
            if line:                     # skip blank lines
                lines.append(line)
        if len(self.buffer) >= MAX_FRAME_BYTES:   # no delimiter in limit
            raise FrameTooLarge(len(self.buffer))
        return lines

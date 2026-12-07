"""Finder clipboard companion for the Views USB session."""

import base64
import json
from pathlib import Path
import socket
import subprocess
import sys
import time

from file_clipboard import FileClipboard
from peer_discovery import REQUEST, answer


helper = Path(sys.argv[1]).resolve()
key = base64.b64decode((Path.home() / ".usb-input-share-key").read_text().strip(), validate=True)
if len(key) != 32:
    raise SystemExit("Invalid pairing key")
sock = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
sock.bind(("::", 45558))
sock.settimeout(0.15)
interface = 0
last_packet_at = 0
clipboard_sequence = None
clipboard_app = None
last_paste = None
last_result = None
paste_app = None


def send(data):
    if interface:
        sock.sendto(data, ("ff02::1", 45559, 0, interface))


def finish(request, result):
    global last_result, clipboard_sequence
    try:
        if isinstance(result, Exception):
            raise result
        subprocess.run([str(helper), "write", *map(str, result)], check=True, timeout=4)
        output = subprocess.check_output([str(helper), "read"], timeout=3)
        clipboard_sequence = json.loads(output)["sequence"]
        with peer.lock:
            peer.last_sequence = clipboard_sequence
            peer.local_offer = None
        last_result = "ready" if json.loads(output)["app"] == paste_app else "staged"
    except (OSError, subprocess.SubprocessError) as error:
        print(f"File paste failed: {error}", file=sys.stderr)
        last_result = "failed"
    peer.control("paste-result", id=request, status=last_result)


def text_arrived(value):
    global clipboard_sequence
    try:
        subprocess.run([str(helper), "writetext"], input=value.encode("utf-8"), check=True, timeout=4)
        board = json.loads(subprocess.check_output([str(helper), "read"], timeout=3))
        clipboard_sequence = board["sequence"]
        with peer.lock:
            peer.last_text_sequence = clipboard_sequence
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"Text paste failed: {error}", file=sys.stderr)


def command(kind, message):
    global last_paste, last_result, paste_app
    request = message.get("id")
    if kind != "paste" or not isinstance(request, str):
        return
    if request == last_paste:
        if last_result:
            peer.control("paste-result", id=request, status=last_result)
        return
    last_paste = request
    last_result = None
    refresh()
    paste_app = clipboard_app
    if not peer.paste(request):
        last_result = "skipped"
        peer.control("paste-result", id=request, status=last_result)


def refresh():
    global clipboard_sequence, clipboard_app
    output = subprocess.check_output([str(helper), "read"], timeout=3)
    board = json.loads(output)
    clipboard_sequence = board["sequence"]
    clipboard_app = board["app"]
    peer.observe(clipboard_sequence, [Path(path) for path in board["paths"]])
    if not board["paths"] and clipboard_sequence != peer.last_text_sequence:
        peer.observe_text(clipboard_sequence, board.get("text", ""))
    peer.text_tick()


peer = FileClipboard(key, send, lambda: clipboard_sequence, finish, command, text_arrived)
next_poll = 0
while True:
    if interface and time.monotonic() >= next_poll:
        if time.monotonic() - last_packet_at > 8:
            interface = 0
        else:
            try:
                refresh()
            except (OSError, ValueError, subprocess.SubprocessError):
                pass
        next_poll = time.monotonic() + .8
    try:
        data, address = sock.recvfrom(1232)
    except socket.timeout:
        continue
    if address[0] == "fe80::1234" and address[3]:
        if data.startswith(REQUEST):
            reply = answer(key, data, socket.gethostname())
            if reply and subprocess.run(
                    ["/usr/sbin/lsof", "-t", "-iUDP:45555"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            ).returncode == 0:
                sock.sendto(reply, ("ff02::1", 45559, 0, address[3]))
            continue
        interface = address[3]
        last_packet_at = time.monotonic()
        peer.feed(data)

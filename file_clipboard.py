"""File offers and paste-triggered requests for the paired Views session."""

from collections import OrderedDict
import hashlib
import hmac
import json
from pathlib import Path
import queue
import tempfile
import threading
import time
from uuid import UUID, uuid4

from file_transfer import HEADER, MAGIC, receive_file, send_file


MAX_FILES = 8
MAX_SIZE = 256 * 1024 * 1024
MAX_TEXT = 700
CONTROL = b"VFC1"


class FileClipboard:
    def __init__(self, key, send, clipboard_sequence, completed, peer_command=None, text_received=None):
        self.key = key
        self.send = send
        self.clipboard_sequence = clipboard_sequence
        self.completed = completed
        self.peer_command = peer_command
        self.text_received = text_received
        self.last_text_sequence = None
        self.local_text = None
        self.text_repeats = 0
        self.seen_text = OrderedDict()
        self.local_offer = None
        self.remote_offer = None
        self.last_sequence = None
        self.remote_sequence = None
        self.last_peer_packet = 0.0
        self.transfers = {}
        self.started = OrderedDict()
        self.pasting = False
        self.lock = threading.RLock()
        self.closed = threading.Event()

    def control(self, kind, **data):
        body = CONTROL + json.dumps({"type": kind, **data}, ensure_ascii=False,
                                    separators=(",", ":")).encode("utf-8")
        if len(body) > 1200:
            return
        self.send(body + hmac.digest(self.key, body, hashlib.sha256))

    def observe(self, sequence, paths):
        with self.lock:
            if sequence != self.last_sequence:
                self.last_sequence = sequence
                chosen = []
                try:
                    if 0 < len(paths) <= MAX_FILES:
                        for path in paths:
                            if not path.is_file():
                                break
                            size = path.stat().st_size
                            if size > MAX_SIZE or not safe_name(path.name):
                                break
                            chosen.append((path, size))
                except OSError:
                    chosen.clear()
                self.local_offer = (uuid4().hex, chosen) if chosen and len(chosen) == len(paths) else None
            offer = self.local_offer
        if offer:
            self.control("offer", id=offer[0], files=[[path.name, size] for path, size in offer[1]])
        else:
            self.control("ping")

    def observe_text(self, sequence, text):
        """Offer short copied text (such as a link) to the peer; None means the clipboard was busy."""
        if text is None:
            return
        with self.lock:
            if sequence == self.last_text_sequence:
                return
            self.last_text_sequence = sequence
            if text and len(text.encode("utf-8")) <= MAX_TEXT:
                self.local_text = (uuid4().hex, text)
                self.text_repeats = 4
            else:
                self.local_text = None
                self.text_repeats = 0

    def text_tick(self):
        with self.lock:
            if not self.local_text or self.text_repeats <= 0:
                return
            self.text_repeats -= 1
            identifier, text = self.local_text
        self.control("text", id=identifier, text=text)

    def feed(self, data):
        if data.startswith(MAGIC) and len(data) >= HEADER.size:
            identifier = HEADER.unpack_from(data)[1]
            with self.lock:
                inbox = self.transfers.get(identifier)
            if inbox:
                try:
                    inbox.put_nowait(data)
                except queue.Full:
                    pass
            return
        if not data.startswith(CONTROL) or not 36 < len(data) <= 1232:
            return
        body, tag = data[:-32], data[-32:]
        if not hmac.compare_digest(hmac.digest(self.key, body, hashlib.sha256), tag):
            return
        try:
            message = json.loads(body[len(CONTROL):])
            kind = message["type"]
            if kind == "offer":
                identifier = UUID(hex=message["id"]).hex
                items = message["files"]
                if not 0 < len(items) <= MAX_FILES or not all(
                    safe_name(name) and type(size) is int and 0 <= size <= MAX_SIZE for name, size in items
                ):
                    return
                with self.lock:
                    self.last_peer_packet = time.monotonic()
                    if not self.remote_offer or self.remote_offer[0] != identifier:
                        self.remote_offer = (identifier, items)
                        self.remote_sequence = self.clipboard_sequence()
            elif kind == "ping":
                with self.lock:
                    self.last_peer_packet = time.monotonic()
                    self.remote_offer = None
            elif kind == "text":
                identifier = UUID(hex=message["id"]).hex
                text = message["text"]
                if (not isinstance(text, str) or not text or "\0" in text
                        or len(text.encode("utf-8")) > MAX_TEXT):
                    return
                with self.lock:
                    self.last_peer_packet = time.monotonic()
                    if identifier in self.seen_text:
                        return
                    self.seen_text[identifier] = None
                    if len(self.seen_text) > 64:
                        self.seen_text.popitem(last=False)
                if self.text_received:
                    self.text_received(text)
            elif kind == "request":
                self._serve(UUID(hex=message["token"]), message["id"], message["index"])
            elif self.peer_command and kind in ("paste", "paste-result"):
                self.peer_command(kind, message)
        except (ValueError, TypeError, KeyError, OSError):
            return

    def paste(self, target):
        with self.lock:
            if (not self.remote_offer or self.pasting or
                    time.monotonic() - self.last_peer_packet > 4 or
                    self.clipboard_sequence() != self.remote_sequence):
                return False
            self.pasting = True
            offer = self.remote_offer
            sequence = self.remote_sequence
        threading.Thread(target=self._fetch, args=(offer, target, sequence), daemon=True).start()
        return True

    def _serve(self, token, offer, index):
        with self.lock:
            if (not self.local_offer or offer != self.local_offer[0] or token in self.started or
                    type(index) is not int or not 0 <= index < len(self.local_offer[1])):
                return
            if self.transfers:
                return
            source = self.local_offer[1][index][0]
            inbox = self.transfers[token.bytes] = queue.Queue(maxsize=32)
            self.started[token] = None
            if len(self.started) > 128:
                self.started.popitem(last=False)

        def run():
            try:
                send_file(source, token, self.key, self.send, inbox)
            except (OSError, ValueError):
                pass
            finally:
                with self.lock:
                    self.transfers.pop(token.bytes, None)

        threading.Thread(target=run, daemon=True).start()

    def _fetch(self, offer, target, sequence):
        folder = None
        files = []
        try:
            cache = Path.home() / "Downloads" / "Views"
            cache.mkdir(parents=True, exist_ok=True)
            folder = Path(tempfile.mkdtemp(prefix="paste-", dir=cache))
            for index, (name, size) in enumerate(offer[1]):
                token = uuid4()
                inbox = queue.Queue(maxsize=32)
                with self.lock:
                    self.transfers[token.bytes] = inbox
                done = threading.Event()

                def request():
                    while not done.is_set() and not self.closed.is_set():
                        self.control("request", id=offer[0], token=token.hex, index=index)
                        done.wait(.45)

                requester = threading.Thread(target=request, daemon=True)
                requester.start()
                try:
                    destination = folder / name
                    files.append(receive_file(destination, size, token, self.key, self.send, inbox))
                finally:
                    done.set()
                    requester.join()
                    with self.lock:
                        self.transfers.pop(token.bytes, None)
            if self.clipboard_sequence() != sequence:
                raise OSError("The destination clipboard changed during the transfer.")
            self.completed(target, files)
        except (OSError, ValueError) as error:
            if folder:
                for path in files:
                    path.unlink(missing_ok=True)
                folder.rmdir()
            self.completed(target, error)
        finally:
            with self.lock:
                self.pasting = False


def safe_name(name):
    return (isinstance(name, str) and 0 < len(name.encode("utf-8")) <= 120
            and name not in (".", "..") and not name.endswith((" ", "."))
            and not any(ch in name for ch in '/\\<>:"|?*\0')
            and all(ord(ch) >= 32 for ch in name)
            and name.split(".")[0].upper() not in {
                "CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
                *(f"LPT{i}" for i in range(1, 10)),
            })

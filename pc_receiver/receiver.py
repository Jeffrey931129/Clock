import argparse
import socket
import threading

import numpy as np
import sounddevice as sd

SAMPLE_RATE = 48000
BYTES_PER_FRAME = 2
MIN_TARGET = SAMPLE_RATE * 60 // 1000
MAX_TARGET = SAMPLE_RATE * 300 // 1000
TARGET_STEP = SAMPLE_RATE * 20 // 1000
SHRINK_STEP = SAMPLE_RATE * 10 // 1000
SHRINK_AFTER = SAMPLE_RATE * 10
MAX_FRAMES = SAMPLE_RATE * 600 // 1000


class AudioBuffer:
    def __init__(self):
        self.data = np.zeros(0, dtype=np.int16)
        self.lock = threading.Lock()
        self.buffering = True
        self.target = MIN_TARGET
        self.stable = 0

    def push(self, chunk):
        samples = np.frombuffer(chunk, dtype="<i2")
        with self.lock:
            self.data = np.concatenate((self.data, samples))
            if len(self.data) > MAX_FRAMES:
                self.data = self.data[-self.target :]

    def pull(self, frames):
        with self.lock:
            available = len(self.data)
            if self.buffering:
                if available < self.target:
                    return np.zeros(frames, dtype=np.int16)
                self.buffering = False
            if available < frames:
                out = np.zeros(frames, dtype=np.int16)
                fade = np.linspace(1.0, 0.0, available)
                out[:available] = (self.data * fade).astype(np.int16)
                self.data = self.data[:0]
                self.buffering = True
                self.target = min(MAX_TARGET, self.target + TARGET_STEP)
                self.stable = 0
                return out
            self.stable += frames
            if self.stable >= SHRINK_AFTER:
                self.stable = 0
                self.target = max(MIN_TARGET, self.target - SHRINK_STEP)
            take = frames
            if available > self.target + MIN_TARGET:
                take = min(available, frames + max(1, frames // 100))
            elif available < self.target // 2:
                take = frames - max(1, frames // 100)
            chunk = self.data[:take].copy()
            self.data = self.data[take:]
        if take == frames:
            return chunk
        positions = np.linspace(0, take - 1, frames)
        return np.interp(positions, np.arange(take), chunk).astype(np.int16)

    def clear(self):
        with self.lock:
            self.data = self.data[:0]
            self.buffering = True
            self.target = MIN_TARGET
            self.stable = 0


def find_device(name):
    candidates = []
    for index, device in enumerate(sd.query_devices()):
        if device["max_output_channels"] == 0:
            continue
        if name.lower() not in device["name"].lower():
            continue
        if "16ch" in device["name"]:
            continue
        api = sd.query_hostapis(device["hostapi"])["name"]
        rank = 0 if "WASAPI" in api else 1 if "DirectSound" in api else 2
        candidates.append((rank, index, api))
    if not candidates:
        raise SystemExit(f"Output device containing '{name}' was not found")
    candidates.sort()
    return candidates[0]


def open_stream(buffer, device_name):
    _, index, api = find_device(device_name)
    channels = min(2, sd.query_devices(index)["max_output_channels"])

    def callback(outdata, frames, time, status):
        mono = buffer.pull(frames)
        outdata[:] = np.repeat(mono, channels).tobytes()

    extra = sd.WasapiSettings(auto_convert=True) if "WASAPI" in api else None
    stream = sd.RawOutputStream(
        samplerate=SAMPLE_RATE,
        blocksize=480,
        device=index,
        channels=channels,
        dtype="int16",
        latency="low",
        callback=callback,
        extra_settings=extra,
    )
    stream.start()
    print(f"Output -> {sd.query_devices(index)['name']} ({api})")
    return stream


def serve(port, buffer):
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("0.0.0.0", port))
    server.listen(1)
    print(f"Listening on port {port}")
    while True:
        conn, addr = server.accept()
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        print(f"Connected {addr[0]}")
        buffer.clear()
        pending = b""
        try:
            while True:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                chunk = pending + chunk
                usable = len(chunk) - len(chunk) % BYTES_PER_FRAME
                pending = chunk[usable:]
                buffer.push(chunk[:usable])
        except OSError:
            pass
        finally:
            conn.close()
            buffer.clear()
            print(f"Disconnected {addr[0]}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=7700)
    parser.add_argument("--device", default="CABLE Input")
    parser.add_argument("--list", action="store_true")
    args = parser.parse_args()
    if args.list:
        print(sd.query_devices())
        return
    buffer = AudioBuffer()
    stream = open_stream(buffer, args.device)
    try:
        serve(args.port, buffer)
    except KeyboardInterrupt:
        pass
    finally:
        stream.stop()
        stream.close()


if __name__ == "__main__":
    main()

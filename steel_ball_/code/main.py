#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
MaixCAM2 steel-ball detection + UART report  (YOLO26, single class 'ball')

Copy onto the board:
    /root/models/ball_v5_1024.mud
    /root/models/ball_v5_1024_npu.axmodel
    /root/models/ball_v5_1024_vnpu.axmodel

Tuning notes at the bottom of the file.
"""

import socket
import struct

from maix import app, camera, display, image, nn, uart, pinmap, err, time

# ----------------------------------------------------------------- config
MODEL = "/root/models/ball_v5_1024.mud"

# Low-latency camera profile for the 25 cm balance-bar task.
# The model remains 1024x768; YOLO26 resizes this 4:3 camera frame internally
# and maps the detections back to the camera coordinate system.
CAM_W = 640
CAM_H = 480
CAM_FPS = 60
CAM_BUFFERS = 1
CAM_EXPOSURE_US = 1000
# MaixCAM2 reports ISO/gain in the driver's fixed-point representation.
# 65536 requests approximately unity (1.0x) sensor gain.
CAM_ISO = 65536

# Leave False until the MSPM0 is wired up, or the missing UART raises on boot.
ENABLE_UART = False

# VOFA+ JustFloat image streaming over the USB virtual network adapter.
# The detector keeps running if VOFA+ is closed and reconnects automatically.
ENABLE_VOFA = True
VOFA_SERVER_IPS = ("10.200.154.101", "10.200.154.100")
VOFA_SERVER_PORT = 1347
VOFA_IMAGE_ID = 0
VOFA_JPEG_QUALITY = 80
VOFA_SEND_EVERY = 1
VOFA_RETRY_EVERY = 60
VOFA_SEND_TIMEOUT_S = 0.02

# Small/far balls detect in only ~half the frames (FLICKER), but confidence
# when they DO hit is healthy. Keep the floor low so a dim small ball still
# passes on its hit frames; the tracker below rejects lone strays by requiring
# a couple of consistent hits before it draws green.
CONF_TH = 0.20

# yolo26 uses a one2one (NMS-free) head, so this IoU is retained only for API
# compatibility and has little effect. Kept at 0.7 to match the v2 script.
IOU_TH = 0.7

# ---- tracker (fixes the "green box flickers / vanishes on small balls") ----
# ROOT CAUSE of the old blink: the previous voter only emitted a box when the
# CURRENT frame had a detection. On any miss frame -> no green box that frame ->
# the box blinks off. A small ball misses ~every other frame, so it strobes.
#
# The tracker keeps a CONFIRMED target on screen through miss frames by COASTING
# it at its last known position for up to COAST_MAX frames. A 50%-duty ball
# never stacks COAST_MAX consecutive misses, so its green box stays lit
# continuously instead of strobing. EMA smoothing kills the per-frame jitter.
CONFIRM_HITS = 2     # hits before a track is drawn (rejects 1-frame strays)
COAST_MAX = 2        # short coast reduces visible trailing on fast-moving balls
MATCH_DIST = 55      # px; center distance that still counts as "the same ball"
EMA_ALPHA = 0.8      # follow new measurements faster to reduce tracking lag

UART_DEV = "/dev/ttyS4"
UART_BAUD = 9600

# ----------------------------------------------------------------- uart
ser = None
if ENABLE_UART:
    err.check_raise(pinmap.set_pin_function("A21", "UART4_TX"), "set A21 failed")
    err.check_raise(pinmap.set_pin_function("A22", "UART4_RX"), "set A22 failed")
    ser = uart.UART(UART_DEV, UART_BAUD)


def calc_bcc(data):
    b = 0
    for x in data:
        b ^= x
    return b


def send_target(cam_w, cam_h, tx, ty):
    """K210 protocol, 11-byte frame: 0xCC + W + H + X + Y + BCC + 0xDD"""
    if ser is None:
        return
    payload = struct.pack("<BHHHH", 0xCC, cam_w, cam_h, int(tx), int(ty))
    ser.write(payload + bytes([calc_bcc(payload), 0xDD]))


# ----------------------------------------------------------------- vofa
def connect_vofa():
    last_error = None
    for server_ip in VOFA_SERVER_IPS:
        sock = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(0.5)
            sock.connect((server_ip, VOFA_SERVER_PORT))
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            # Image transmission must never stall the motor-control loop.
            sock.settimeout(VOFA_SEND_TIMEOUT_S)
            print(f"[vofa] connected to {server_ip}:{VOFA_SERVER_PORT}")
            return sock
        except OSError as e:
            last_error = e
            try:
                sock.close()
            except Exception:
                pass
    print(f"[vofa] connect failed: {last_error}")
    return None


def send_vofa_image(sock, img):
    try:
        try:
            jpg = img.to_jpeg(VOFA_JPEG_QUALITY).to_bytes()
        except TypeError:
            jpg = img.to_jpeg().to_bytes()
        header = struct.pack(
            "<7i",
            VOFA_IMAGE_ID,
            len(jpg),
            -1,
            -1,
            27,
            0x7F800000,
            0x7F800000,
        )
        sock.sendall(header + jpg)
        return sock
    except OSError as e:
        print(f"[vofa] send failed: {e}")
        try:
            sock.close()
        except Exception:
            pass
        return None


# ----------------------------------------------------------------- tracking
class Track:
    __slots__ = ("cx", "cy", "w", "h", "score", "hits", "misses", "confirmed")

    def __init__(self, cx, cy, w, h, score):
        self.cx, self.cy, self.w, self.h, self.score = cx, cy, w, h, score
        self.hits, self.misses, self.confirmed = 1, 0, False


class Tracker:
    """Multi-target tracker with coasting.

    Confirmed targets keep being reported even on frames where the model missed
    them (up to COAST_MAX consecutive misses), drawn at their last known/EMA
    position. This is what stops the green box from strobing on flickery small
    balls. Returns the list of confirmed, still-alive tracks each frame.
    """

    def __init__(self):
        self.tracks = []

    def update(self, dets):
        used = [False] * len(dets)
        d2max = MATCH_DIST * MATCH_DIST
        # 1) match existing tracks to nearest unused detection
        for t in self.tracks:
            best, bestd = -1, d2max
            for i, d in enumerate(dets):
                if used[i]:
                    continue
                dd = (d[0] - t.cx) ** 2 + (d[1] - t.cy) ** 2
                if dd < bestd:
                    bestd, best = dd, i
            if best >= 0:
                d = dets[best]
                used[best] = True
                a = EMA_ALPHA
                t.cx = a * d[0] + (1 - a) * t.cx
                t.cy = a * d[1] + (1 - a) * t.cy
                t.w = a * d[2] + (1 - a) * t.w
                t.h = a * d[3] + (1 - a) * t.h
                t.score = d[4]
                t.hits += 1
                t.misses = 0
                if t.hits >= CONFIRM_HITS:
                    t.confirmed = True
            else:
                t.misses += 1  # coasting: hold last position, count the miss
        # 2) spawn tracks for detections that matched nothing
        for i, d in enumerate(dets):
            if not used[i]:
                self.tracks.append(Track(*d))
        # 3) drop tracks that have coasted too long (target truly gone)
        self.tracks = [t for t in self.tracks if t.misses <= COAST_MAX]
        # 4) report confirmed survivors (including those currently coasting)
        return [t for t in self.tracks if t.confirmed]


# ----------------------------------------------------------------- main
# Dual buffering overlaps NPU execution and input preparation. Camera buffering
# is kept at one frame independently, so the control loop reads the newest frame
# instead of working through an old capture queue.
detector = nn.YOLO26(model=MODEL, dual_buff=True)
cam = camera.Camera(
    CAM_W,
    CAM_H,
    detector.input_format(),
    fps=CAM_FPS,
    buff_num=CAM_BUFFERS,
)
cam.exposure(CAM_EXPOSURE_US)
cam.iso(CAM_ISO)
disp = display.Display()
tracker = Tracker()

W, H = cam.width(), cam.height()
print(
    f"[ball] model loaded, input {detector.input_width()}x"
    f"{detector.input_height()}, labels={detector.labels}"
)
print(
    f"[camera] {cam.width()}x{cam.height()}, fps={cam.fps():.1f}, "
    f"format={cam.format()}, buffers={cam.buff_num()}, "
    f"exposure={cam.exposure()}us, gain={cam.gain()}"
)
print(
    f"[isp] iso={cam.iso()}, luma={cam.luma()}, "
    f"contrast={cam.constrast()}, saturation={cam.saturation()}, "
    f"awb={cam.awb_mode()}"
)

fps_t = time.ticks_ms()
frames = 0
vofa_sock = None

while not app.need_exit():
    img = cam.read()
    objs = detector.detect(img, conf_th=CONF_TH, iou_th=IOU_TH)

    dets = [(o.x + o.w // 2, o.y + o.h // 2, o.w, o.h, o.score) for o in objs]
    stable = tracker.update(dets)

    # faint blue = this frame's raw detections (will flicker -- that's expected)
    for o in objs:
        img.draw_rect(o.x, o.y, o.w, o.h, image.COLOR_BLUE, 1)

    # green = confirmed tracks. Drawn every frame, INCLUDING coast frames where
    # the model missed the ball, so the box stays lit instead of strobing.
    for t in stable:
        x = int(t.cx - t.w / 2)
        y = int(t.cy - t.h / 2)
        w = int(t.w)
        h = int(t.h)
        img.draw_rect(x, y, w, h, image.COLOR_GREEN, 2)
        img.draw_string(x, max(0, y - 14), f"{t.score:.2f}", image.COLOR_GREEN)

    if stable:
        # Report the largest (nearest/clearest). Change this line if the task
        # wants a different pick (most central, leftmost, ...).
        tgt = max(stable, key=lambda t: t.w * t.h)
        send_target(W, H, int(tgt.cx), int(tgt.cy))
        img.draw_cross(int(tgt.cx), int(tgt.cy), image.COLOR_RED, 8, 2)

    img.draw_string(4, 4, f"{len(objs)} det / {len(stable)} tracked",
                    image.COLOR_RED)

    if ENABLE_VOFA and frames % VOFA_SEND_EVERY == 0:
        if vofa_sock is None and frames % VOFA_RETRY_EVERY == 0:
            vofa_sock = connect_vofa()
        if vofa_sock is not None:
            vofa_sock = send_vofa_image(vofa_sock, img)

    disp.show(img)

    frames += 1
    if frames % 30 == 0:
        now = time.ticks_ms()
        print(f"[ball] {30000.0 / max(1, now - fps_t):.1f} fps")
        fps_t = now

if vofa_sock is not None:
    vofa_sock.close()

# -*- coding: utf-8 -*-
"""
桌面音频波形壁纸 (Audio Wave Wallpaper)
=======================================
从系统混音输出（WASAPI loopback）实时抓取正在播放的声音，把波形 / 频谱
画在 Windows 桌面壁纸层上（在桌面图标下方，不挡图标、不挡任务栏）。

16 种样式，键盘切换，纯黑背景。

作者：为 StackInsteadOfThink 定制
"""
import os
import sys
import math
import time
import json
import queue
import ctypes
import socket
import argparse
import threading
import subprocess
import traceback
import warnings
from ctypes import wintypes

import numpy as np
import pygame

try:
    import tkinter  # noqa: F401  冻结版内部拉起选择条时要用
    import tkinter.filedialog  # noqa: F401
    import tkinter.messagebox  # noqa: F401
    import tkinter.font  # noqa: F401
except Exception:
    pass

warnings.simplefilter("ignore")

FROZEN = bool(getattr(sys, "frozen", False))
if FROZEN:
    # 打包成 exe 后：数据/日志/状态放 exe 旁边，脚本资源在解包目录里
    APP_DIR = os.path.dirname(os.path.abspath(sys.executable))
    RES_DIR = getattr(sys, "_MEIPASS", APP_DIR)
else:
    APP_DIR = os.path.dirname(os.path.abspath(__file__))
    RES_DIR = APP_DIR

LOG_PATH = os.path.join(APP_DIR, "run.log")
SHOT_DIR = os.path.join(APP_DIR, "shots")
PID_PATH = os.path.join(APP_DIR, "wallpaper.pid")
PANEL_SCRIPT = os.path.join(RES_DIR, "样式控制条.py")
STATE_PATH = os.path.join(APP_DIR, "current_style.txt")
CMD_PORT = 56566

BLACK = (0, 0, 0)
SR = 44100
BLOCK = 1024
WAVE_LEN = 4096
BANDS = 96
GOLD = 2.399963229728653   # 黄金角，用来把频谱方向打散到整个 360 度

# 4 套配色主题：15 个形态 × 4 套配色 = 60 种样式（顶部选择条分 4 页）
# (名字, 主色起点, 主色终点, 副色起点, 副色终点, 频谱色起点, 频谱色终点, 强调色相)
THEMES = [
    ("青蓝", 0.47, 0.60, 0.78, 0.95, 0.02, 0.78, 0.52),
    ("熔金", 0.06, 0.13, 0.03, 0.97, 0.00, 0.72, 0.09),
    ("翠绿", 0.40, 0.52, 0.52, 0.62, 0.30, 0.55, 0.45),
    ("绯红", 0.99, 0.06, 0.75, 0.92, 0.95, 0.60, 0.99),
]
PER_PAGE = 15


# --------------------------------------------------------------------------
# 基础工具
# --------------------------------------------------------------------------
def log(msg):
    line = time.strftime("%Y-%m-%d %H:%M:%S") + "  " + str(msg)
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def hsv(h, s, v):
    """h in 0..1, returns (r,g,b) 0..255"""
    h = h % 1.0
    i = int(h * 6.0)
    f = h * 6.0 - i
    p = v * (1.0 - s)
    q = v * (1.0 - s * f)
    t = v * (1.0 - s * (1.0 - f))
    i %= 6
    if i == 0:
        r, g, b = v, t, p
    elif i == 1:
        r, g, b = q, v, p
    elif i == 2:
        r, g, b = p, v, t
    elif i == 3:
        r, g, b = p, q, v
    elif i == 4:
        r, g, b = t, p, v
    else:
        r, g, b = v, p, q
    return (int(r * 255), int(g * 255), int(b * 255))


def make_palette(h0, h1, sat=0.85, val=1.0, n=256, gamma=1.0):
    """沿色相做 256 色渐变表"""
    out = []
    for i in range(n):
        f = i / (n - 1.0)
        v = val * (f ** gamma) if gamma != 1.0 else val
        out.append(hsv(h0 + (h1 - h0) * f, sat, max(0.02, v)))
    return out


def dim_palette(pal, k):
    return [(int(r * k), int(g * k), int(b * k)) for (r, g, b) in pal]


def mix(c1, c2, k):
    """颜色线性插值，k=0 取 c1，k=1 取 c2"""
    k = max(0.0, min(1.0, k))
    return (int(c1[0] + (c2[0] - c1[0]) * k),
            int(c1[1] + (c2[1] - c1[1]) * k),
            int(c1[2] + (c2[2] - c1[2]) * k))


def resample(data, n):
    if data.size == n:
        return data
    if data.size < 2:
        return np.zeros(n, np.float32)
    return np.interp(np.linspace(0, data.size - 1, n),
                     np.arange(data.size), data).astype(np.float32)


def polyline(surf, pts, pal, width=2):
    """逐段上色的折线（坐标自动取整）"""
    m = max(1, len(pts) - 1)
    for i in range(m):
        c = pal[min(255, i * 255 // m)]
        a = (int(pts[i][0]), int(pts[i][1]))
        b = (int(pts[i + 1][0]), int(pts[i + 1][1]))
        pygame.draw.line(surf, c, a, b, width)


# --------------------------------------------------------------------------
# 音频引擎：系统混音 loopback
# --------------------------------------------------------------------------
class AudioEngine(threading.Thread):
    daemon = True

    def __init__(self, force_demo=False):
        super().__init__(name="AudioEngine")
        self.lock = threading.Lock()
        self.wave = np.zeros(WAVE_LEN, np.float32)
        self.wl = np.zeros(WAVE_LEN, np.float32)
        self.wr = np.zeros(WAVE_LEN, np.float32)
        self.running = True
        self.mode = "init"          # loopback / demo
        self.device = ""
        self.err = ""
        self.force_demo = force_demo
        self._demo_t = 0.0

    # ---- 对外 ----
    def snapshot(self):
        with self.lock:
            return self.wave.copy(), self.wl.copy(), self.wr.copy()

    def _push(self, mono, l, r):
        k = mono.size
        if k <= 0:
            return
        if k >= WAVE_LEN:
            mono, l, r = mono[-WAVE_LEN:], l[-WAVE_LEN:], r[-WAVE_LEN:]
            k = WAVE_LEN
        with self.lock:
            self.wave = np.concatenate((self.wave[k:], mono.astype(np.float32)))
            self.wl = np.concatenate((self.wl[k:], l.astype(np.float32)))
            self.wr = np.concatenate((self.wr[k:], r.astype(np.float32)))

    # ---- demo 信号（没有声音设备时的占位演示）----
    def _demo_chunk(self):
        n = BLOCK
        t = self._demo_t
        tt = t + np.arange(n, dtype=np.float32) / SR
        self._demo_t += n / SR
        swell = 0.6 + 0.4 * math.sin(2 * math.pi * 0.37 * self._demo_t)
        sig = 0.20 * np.sin(2 * math.pi * 110 * tt) * swell
        sig += 0.11 * np.sin(2 * math.pi * 220 * tt + 0.4)
        sig += 0.07 * np.sin(2 * math.pi * 330 * tt + 1.1)
        sig += 0.045 * np.sin(2 * math.pi * 880 * tt) * (0.5 + 0.5 * np.sin(2 * math.pi * 2.3 * tt))
        sig += 0.03 * np.sin(2 * math.pi * 2400 * tt) * (0.5 + 0.5 * np.sin(2 * math.pi * 5.1 * tt))
        kick = math.exp(-(self._demo_t * 2.0 % 1.0) * 9) * 0.5
        sig += kick * np.sin(2 * math.pi * 62 * tt)
        sig += np.random.randn(n).astype(np.float32) * 0.008
        left = (sig * 0.9).astype(np.float32)
        right = (sig * 0.7 + 0.12 * np.sin(2 * math.pi * 440 * tt + 0.9)).astype(np.float32)
        return (sig * 0.8).astype(np.float32), left, right

    def _demo_loop(self, seconds=None):
        self.mode = "demo"
        t_end = None if seconds is None else time.time() + seconds
        while self.running and (t_end is None or time.time() < t_end):
            mono, l, r = self._demo_chunk()
            self._push(mono, l, r)
            time.sleep(BLOCK / SR)

    # ---- 真实捕获 ----
    def _run_capture(self):
        import soundcard as sc
        spk = sc.default_speaker()
        mic = sc.get_microphone(id=str(spk.name), include_loopback=True)
        self.device = spk.name
        with mic.recorder(samplerate=SR, channels=2, blocksize=BLOCK) as rec:
            self.mode = "loopback"
            self.err = ""
            log("已连接系统音频: " + str(spk.name))
            while self.running:
                data = rec.record(numframes=BLOCK)
                if data is None or len(data) == 0:
                    continue
                if data.ndim == 1:
                    data = np.stack([data, data], axis=1)
                l = data[:, 0]
                r = data[:, 1] if data.shape[1] > 1 else data[:, 0]
                self._push((l + r) * 0.5, l, r)

    def run(self):
        if self.force_demo:
            self._demo_loop()
            return
        while self.running:
            try:
                self._run_capture()
            except Exception as e:
                self.err = "%s: %s" % (type(e).__name__, e)
                log("系统音频捕获失败 -> " + self.err + "（改用演示信号，2 秒后重试）")
                self._demo_loop(seconds=2.0)
                time.sleep(0)


# --------------------------------------------------------------------------
# 频谱分析
# --------------------------------------------------------------------------
class Analyzer:
    def __init__(self, nfft=2048):
        self.nfft = nfft
        self.win = np.hanning(nfft).astype(np.float32)
        freqs = np.fft.rfftfreq(nfft, 1.0 / SR)
        hi = min(16000.0, SR * 0.45)
        edges = np.geomspace(35.0, hi, BANDS + 1)
        idx = np.searchsorted(freqs, edges)
        idx = np.clip(idx, 1, freqs.size - 1)
        for i in range(1, idx.size):
            if idx[i] <= idx[i - 1]:
                idx[i] = idx[i - 1] + 1
        idx = np.clip(idx, 1, freqs.size - 1)
        self.starts = idx[:-1].astype(np.intp)   # 32 位 numpy 的 reduceat 只吃 intp
        self.counts = np.maximum(1, idx[1:] - idx[:-1]).astype(np.float32)
        # reduceat 要求 starts 严格递增且 < nbins
        keep = np.ones(self.starts.size, bool)
        for i in range(1, self.starts.size):
            if self.starts[i] <= self.starts[i - 1]:
                keep[i] = False
                self.starts[i] = self.starts[i - 1] + 1
        self.starts = np.clip(self.starts, 0, freqs.size - 2)

        self.spec = np.zeros(BANDS, np.float32)
        self.peak = np.zeros(BANDS, np.float32)
        self.prev = np.zeros(BANDS, np.float32)
        self.gain = 1.0
        self.level = 0.0
        self.level_raw = 0.0

    def update(self, wave, dt):
        seg = wave[-self.nfft:]
        if seg.size < self.nfft:
            seg = np.pad(seg, (self.nfft - seg.size, 0))
        mag = np.abs(np.fft.rfft(seg * self.win)).astype(np.float32)
        vals = np.add.reduceat(mag, self.starts) / self.counts

        # 长度不设阈值：每一帧把最响的那条频带拉满量程（1.0 = 顶到屏幕边），
        # 其余频带按相对关系等比铺开，所以任何音量都能顶满，强弱层次也还在。
        lv = float(np.sqrt(np.mean(np.square(wave[-1024:]))))
        self.level_raw = lv
        mx = float(vals.max())
        if mx < 1e-5 or lv < 0.0015:
            v = np.zeros_like(vals)
        else:
            rel = np.power(vals / mx, 0.55)          # 0.55 次幂把弱频带提上来，整片饱满
            drive = 0.88 + 0.22 * min(1.0, lv / 0.06)
            v = np.clip(rel * drive * 1.12, 0.0, 1.15)   # 允许轻微越界，多余部分画到屏幕外被裁掉

        up = v > self.prev
        self.prev = np.where(up, v * 0.72 + self.prev * 0.28, self.prev * (0.90 ** (dt * 60)))
        self.prev = np.clip(self.prev, 0.0, 1.15)
        self.spec = self.prev
        self.peak = np.maximum(self.peak - 0.010 * (dt * 60), self.spec)
        target = min(1.0, lv * 3.4)
        self.level += (target - self.level) * min(1.0, 0.25 * (dt * 60))
        return self.spec


# --------------------------------------------------------------------------
# 样式 1-16
# --------------------------------------------------------------------------
def st01_scope(S):
    """01 经典示波：一条横贯屏幕的波形线"""
    W, H = S.W, S.H
    n = 700
    y = resample(S.wn[-2048:], n)
    xs = np.linspace(W * 0.05, W * 0.95, n)
    ys = H * 0.5 - y * H * 0.48
    pts = [(int(xs[i]), int(ys[i])) for i in range(n)]
    polyline(S.surf, pts, S.pal_dim, 8)
    polyline(S.surf, pts, S.pal_dim2, 4)
    polyline(S.surf, pts, S.pal, 2)


def st02_mirror(S):
    """02 镜像声带：以中线为轴上下对称的声压带"""
    W, H = S.W, S.H
    n = 620
    y = np.abs(resample(S.wn[-2048:], n))
    span = W * 0.9
    x0 = W * 0.05
    colw = max(1, int(span / n * 1.4))
    cy = H * 0.5
    for i in range(n):
        x = int(x0 + i * span / n)
        hh = y[i] * H * 0.49
        c = mix((6, 8, 12), S.pal_freq[min(255, int(i * 255 / n))], 0.35 + 0.65 * y[i])
        pygame.draw.line(S.surf, c, (x, int(cy - hh)), (x, int(cy + hh)), colw)
    pygame.draw.line(S.surf, (24, 26, 32), (int(x0), int(cy)), (int(x0 + span), int(cy)), 1)


def st03_bars(S):
    """03 频谱柱：从左到右一条彩虹，越高越亮"""
    W, H = S.W, S.H
    B = S.spec.size
    x0, span = W * 0.06, W * 0.88
    bw = span / B
    base = H - 1
    for i in range(B):
        v = float(S.spec[i])
        h = max(1.5, v * base)
        tone = S.pal_freq[min(255, int(i * 255 / (B - 1)))]
        c = mix((8, 9, 14), tone, 0.28 + 0.72 * v)
        pygame.draw.rect(S.surf, c,
                         (int(x0 + i * bw + bw * 0.16), int(base - h),
                          max(1, int(bw * 0.68)), int(h)))
        if v > 0.06:
            pygame.draw.rect(S.surf, mix(c, (255, 255, 255), 0.45),
                             (int(x0 + i * bw + bw * 0.16), int(base - h),
                              max(1, int(bw * 0.68)), max(1, int(h * 0.10) + 1)))
    pygame.draw.line(S.surf, (26, 28, 34), (int(x0), int(base)), (int(x0 + span), int(base)), 1)


def st04_bars_peak(S):
    """04 峰值柱：宽柱 + 会缓慢下落的峰值帽"""
    W, H = S.W, S.H
    B = S.spec.size
    nbar = 48
    x0, span = W * 0.07, W * 0.86
    bw = span / nbar
    base = H - 1
    sp = resample(S.spec, nbar)
    pk = resample(S.peak, nbar)
    for i in range(nbar):
        v = float(sp[i])
        p = float(pk[i])
        h = max(2.0, v * base)
        tone = S.pal_freq[min(255, int(i * 255 / (nbar - 1)))]
        c = mix((8, 9, 14), tone, 0.30 + 0.70 * v)
        pygame.draw.rect(S.surf, c,
                         (int(x0 + i * bw + bw * 0.14), int(base - h),
                          max(2, int(bw * 0.72)), int(h)))
        if v > 0.04:
            cy = int(base - p * base - 8)
            pygame.draw.rect(S.surf, (238, 246, 252),
                             (int(x0 + i * bw + bw * 0.1), cy, max(2, int(bw * 0.8)), 4))
    pygame.draw.line(S.surf, (26, 28, 34), (int(x0), int(base)), (int(x0 + span), int(base)), 1)


def st05_curve(S):
    """05 曲线面积：平滑频谱曲线 + 半透明渐变填充"""
    W, H = S.W, S.H
    B = S.spec.size
    x0, span = W * 0.05, W * 0.90
    base = H - 1
    pts = [(int(x0 + i * span / (B - 1)), int(base - float(S.spec[i]) * (H - 1))) for i in range(B)]
    S.overlay.fill((0, 0, 0, 0))
    pygame.draw.polygon(S.overlay, (0, 105, 150, 175),
                        pts + [(int(x0 + span), int(base)), (int(x0), int(base))])
    mid = [(x, int(base - (base - y) * 0.42)) for (x, y) in pts]
    pygame.draw.polygon(S.overlay, (60, 230, 250, 80),
                        mid + [(int(x0 + span), int(base)), (int(x0), int(base))])
    S.surf.blit(S.overlay, (0, 0))
    polyline(S.surf, pts, S.pal, 3)


def st06_ring(S):
    """06 圆环频谱：围绕中心的放射状频谱"""
    W, H = S.W, S.H
    B = S.spec.size
    cx, cy = W * 0.5, H * 0.5
    R = min(W, H) * 0.165
    L = min(W, H) * 0.5 - R - 6           # 放射长度不设上限，最响时顶到屏幕边缘
    pygame.draw.circle(S.surf, (16, 18, 24), (int(cx), int(cy)), int(R), 1)
    ca, sa = S.ring_cos, S.ring_sin
    for i in range(B):
        v = float(S.spec[i])
        r2 = R + 4 + v * L
        c = S.pal_freq[min(255, int(i * 255 / B))]
        c = mix((10, 12, 18), c, 0.30 + 0.70 * v)
        r1 = R + 3
        pygame.draw.line(S.surf, c,
                         (int(cx + ca[i] * r1), int(cy + sa[i] * r1)),
                         (int(cx + ca[i] * r2), int(cy + sa[i] * r2)), 3)


def st07_ring_scope(S):
    """07 环形示波：把波形绕成一个抖动的圆"""
    W, H = S.W, S.H
    n = 620
    y = resample(S.wn[-2048:], n)
    cx, cy = W * 0.5, H * 0.5
    R = min(W, H) * 0.26
    pts = []
    for i in range(n):
        a = 2 * math.pi * i / n - math.pi / 2
        r = R * (1.0 + y[i])            # 振幅最大时半径翻倍，直抵边缘
        pts.append((cx + math.cos(a) * r, cy + math.sin(a) * r))
    pts.append(pts[0])
    polyline(S.surf, pts, S.pal_dim, 7)
    polyline(S.surf, pts, S.pal, 2)


def st08_lissajous(S):
    """08 立体声 XY：左右声道的李萨如图形"""
    W, H = S.W, S.H
    n = 420
    l = resample(S.wln[-2048:], n)
    r = resample(np.roll(S.wrn, 50)[-2048:], n)
    l = l / (np.abs(l).max() + 1e-6)
    r = r / (np.abs(r).max() + 1e-6)
    cx, cy = W * 0.5, H * 0.5
    sc = min(W, H) * 0.36
    pts = [(cx + l[i] * sc, cy - r[i] * sc) for i in range(n)]
    polyline(S.surf, pts, S.pal_dim, 6)
    polyline(S.surf, pts, S.pal, 2)
    pygame.draw.line(S.surf, (18, 26, 22), (int(cx - sc), int(cy)), (int(cx + sc), int(cy)), 1)
    pygame.draw.line(S.surf, (18, 26, 22), (int(cx), int(cy - sc)), (int(cx), int(cy + sc)), 1)


def st09_waterfall(S):
    """09 瀑布图：向下滚动的频谱热力图"""
    W, H = S.W, S.H
    wf = S.waterfall
    wf.scroll(dy=1)
    B = S.spec.size
    for i in range(B):
        v = float(S.spec[i])
        c = S.heat[min(255, int(v * 255))]
        pygame.draw.rect(wf, c, (i, 0, 1, 1))
    tw = int(W * 0.66)
    th = int(H * 0.80)
    tx = int(W * 0.5 - tw / 2)
    ty = int(H * 0.5 - th / 2)
    scaled = pygame.transform.scale(wf, (tw, th))
    S.surf.blit(scaled, (tx, ty))
    pygame.draw.rect(S.surf, (30, 32, 40), (tx - 1, ty - 1, tw + 2, th + 2), 1)


def st11_led(S):
    """11 点阵 LED：像老式频谱灯一样的点阵"""
    W, H = S.W, S.H
    cols, rows = 64, 26
    mx = W * 0.04
    cw = (W - 2 * mx) / cols
    chh = (H - 16) / rows
    y0 = 8
    B = S.spec.size
    off = (12, 14, 18)
    for c in range(cols):
        v = float(S.spec[min(B - 1, int(c * B / cols))])
        lit = min(rows, int(round(v * rows)))
        for r in range(rows):
            y = y0 + (rows - 1 - r) * chh
            if r < lit:
                if r > rows * 0.72:
                    col = (255, 90, 60)
                elif r > rows * 0.45:
                    col = (250, 200, 70)
                else:
                    col = S.pal[min(255, int(200 - r * 12))]
            else:
                col = off
            pygame.draw.rect(S.surf, col,
                             (int(mx + c * cw + cw * 0.22), int(y + chh * 0.22),
                              max(2, int(cw * 0.56)), max(2, int(chh * 0.56))))


def st12_spiral(S):
    """12 螺旋臂：三臂对数螺旋，频谱驱动张开"""
    W, H = S.W, S.H
    n = 180
    cx, cy = W * 0.5, H * 0.5
    R = min(W, H) * 0.36
    B = S.spec.size
    for arm in range(3):
        base_a = arm * 2 * math.pi / 3
        pts = []
        for i in range(n):
            f = i / (n - 1.0)
            a = f * math.pi * 5.0 + S.t * 0.7 + base_a
            v = float(S.spec[min(B - 1, int(f * (B - 1)))])
            r = R * f + v * 46 * math.sin(f * math.pi)
            pts.append((cx + math.cos(a) * r, cy + math.sin(a) * r))
        polyline(S.surf, pts, S.pal_dim, 4)
        polyline(S.surf, pts, S.pal, 2)
        for i in range(0, n, 9):
            f = i / (n - 1.0)
            pygame.draw.circle(S.surf, S.pal[min(255, int(f * 255))],
                               (int(pts[i][0]), int(pts[i][1])), 2)


def st13_center_bars(S):
    """13 中心对称柱：从屏幕中心向左右镜像展开"""
    W, H = S.W, S.H
    B = S.spec.size
    half = B // 2
    cx = W * 0.5
    base = H - 1
    maxlen = W * 0.46
    bw_r = maxlen / half
    for i in range(half):
        v = float(S.spec[i])
        h = max(2.0, v * base)
        xr = cx + i * bw_r
        xl = cx - (i + 1) * bw_r
        cr = mix((8, 9, 14), S.pal[min(255, int(i * 255 / half))], 0.25 + 0.75 * v)
        cl = mix((8, 9, 14), S.pal2[min(255, int(i * 255 / half))], 0.25 + 0.75 * v)
        pygame.draw.rect(S.surf, cr, (int(xr + bw_r * 0.12), int(base - h),
                                      max(1, int(bw_r * 0.76)), int(h)))
        pygame.draw.rect(S.surf, cl, (int(xl + bw_r * 0.12), int(base - h),
                                      max(1, int(bw_r * 0.76)), int(h)))


def st14_blocks(S):
    """14 赛博音块：方块堆叠的包络音量表"""
    W, H = S.W, S.H
    cols, blocks = 56, 12
    y = np.abs(resample(S.wn, cols * 4).reshape(cols, 4)).max(axis=1)
    mx = float(y.max())
    if mx > 0.004:
        y = np.clip(np.power(y / mx, 0.6), 0, 1)
    else:
        y = np.zeros_like(y)
    x0 = W * 0.06
    span = W * 0.88
    cw = span / cols
    base = H - 1
    cell = (H - 2) / blocks
    for i in range(cols):
        lit = int(y[i] * blocks + 0.5)
        for b in range(lit):
            f = b / blocks
            c = mix(S.pal2[min(255, int(f * 200))], (90, 255, 235), f * 0.75)
            pygame.draw.rect(S.surf, c,
                             (int(x0 + i * cw + cw * 0.14), int(base - (b + 1) * cell + cell * 0.12),
                              max(1, int(cw * 0.72)), max(1, int(cell * 0.74))))
    pygame.draw.line(S.surf, (40, 30, 46), (int(x0), int(base + 2)), (int(x0 + span), int(base + 2)), 1)


def st15_minimal(S):
    """15 极简脉冲：一条几乎平静的细线"""
    W, H = S.W, S.H
    n = 700
    y = resample(S.wn[-2048:], n)
    xs = np.linspace(W * 0.02, W * 0.98, n)
    ys = H * 0.5 - y * H * 0.30
    pts = [(int(xs[i]), int(ys[i])) for i in range(n)]
    pygame.draw.line(S.surf, S.accent2, (int(W * 0.02), int(H * 0.5)), (int(W * 0.98), int(H * 0.5)), 1)
    polyline(S.surf, pts, S.pal_dim, 3)
    polyline(S.surf, pts, S.pal, 1)
    cx, cy = W * 0.5, H * 0.5
    r = int(3 + S.level * 26)
    pygame.draw.circle(S.surf, (60, 78, 92), (int(cx), int(cy)), r, 1)
    pygame.draw.circle(S.surf, (170, 200, 220), (int(cx), int(cy)), max(1, r // 3), 1)


def st16_stereo(S):
    """16 立体声双波：上下两条左右声道波形"""
    W, H = S.W, S.H
    n = 480
    l = resample(S.wln[-2048:], n)
    r = resample(S.wrn[-2048:], n)
    xs = np.linspace(W * 0.05, W * 0.95, n)
    pts_l = [(int(xs[i]), int(H * 0.27 - l[i] * H * 0.26)) for i in range(n)]
    pts_r = [(int(xs[i]), int(H * 0.73 + r[i] * H * 0.26)) for i in range(n)]
    polyline(S.surf, pts_l, S.pal_dim, 8)
    polyline(S.surf, pts_l, S.pal, 2)
    polyline(S.surf, pts_r, S.pal2_dim, 8)
    polyline(S.surf, pts_r, S.pal2, 2)
    pygame.draw.line(S.surf, (20, 20, 26), (int(W * 0.05), int(H * 0.5)), (int(W * 0.95), int(H * 0.5)), 1)


SHAPES = [
    ("经典示波", st01_scope),
    ("镜像声带", st02_mirror),
    ("频谱柱", st03_bars),
    ("峰值柱", st04_bars_peak),
    ("曲线面积", st05_curve),
    ("圆环频谱", st06_ring),
    ("环形示波", st07_ring_scope),
    ("立体声XY", st08_lissajous),
    ("瀑布热图", st09_waterfall),
    ("点阵LED", st11_led),
    ("螺旋臂", st12_spiral),
    ("中心对称柱", st13_center_bars),
    ("赛博音块", st14_blocks),
    ("极简脉冲", st15_minimal),
    ("立体声双波", st16_stereo),
]

# 60 种样式 = 15 个形态 × 4 套配色：第 1 页青蓝、第 2 页熔金、第 3 页翠绿、第 4 页绯红
STYLES = []
for _t in range(len(THEMES)):
    for _nm, _fn in SHAPES:
        STYLES.append(("%s·%s" % (_nm, THEMES[_t][0]), _fn))


# --------------------------------------------------------------------------
# 渲染上下文
# --------------------------------------------------------------------------
class Scene:
    def __init__(self, surf, font_s, font_m, overlay):
        self.surf = surf
        self.W, self.H = surf.get_size()
        self.overlay = overlay
        self.font_s = font_s
        self.font_m = font_m
        self.t = 0.0
        self.dt = 1.0 / 50.0
        self.silence = 0.0
        self.analyzer = Analyzer()
        self.wave = np.zeros(WAVE_LEN, np.float32)
        self.wl = np.zeros(WAVE_LEN, np.float32)
        self.wr = np.zeros(WAVE_LEN, np.float32)
        self.spec = np.zeros(BANDS, np.float32)
        self.peak = np.zeros(BANDS, np.float32)
        self.level = 0.0
        self.wgain = 1.0
        self.wn = np.zeros(WAVE_LEN, np.float32)
        self.wln = np.zeros(WAVE_LEN, np.float32)
        self.wrn = np.zeros(WAVE_LEN, np.float32)
        # 调色板（按主题重建，见 set_theme）
        self.theme = -1
        self.breathe = True          # 待机时是否保留"呼吸"波形（关掉就彻底静止）
        self.set_theme(0)
        # 瀑布图热力色：蓝紫 -> 洋红 -> 橙黄
        heat = []
        for i in range(256):
            f = i / 255.0
            if f < 0.45:
                hh = 0.70 + (f / 0.45) * 0.22
            elif f < 0.75:
                hh = 0.92 - ((f - 0.45) / 0.30) * 0.09
            else:
                hh = 0.03 + ((f - 0.75) / 0.25) * 0.11
            vv = 0.22 + 0.78 * (f ** 1.15)
            heat.append(hsv(hh, 0.92, vv))
        self.heat = heat
        # 环形预计算
        n = BANDS
        self.ring_cos = [math.cos(2 * math.pi * i / n) for i in range(n)]
        self.ring_sin = [math.sin(2 * math.pi * i / n) for i in range(n)]
        # 黄金角分布（让各频带方向均匀铺满全屏）
        self.gold_cos = [math.cos(GOLD * i) for i in range(n)]
        self.gold_sin = [math.sin(GOLD * i) for i in range(n)]
        # 瀑布图缓存
        self.waterfall = pygame.Surface((BANDS, 200))
        self.waterfall.fill((0, 0, 0))
        # 扫描点（x, y, vx, vy, px, py）
        self.parts = np.zeros((1200, 6), np.float32)
        self.part_alive = np.zeros(1200, bool)
        self.part_hue = np.random.rand(1200).astype(np.float32)
        self.part_amp = np.zeros(1200, np.float32)
        self.parts[:, 0] = self.W * 0.5
        self.parts[:, 1] = self.H * 0.5
        self.ring_r = 0.0
        self.ring_life = 0.0
        self.ring_amp = 0.0
        self.burst = 0.0

    def set_theme(self, i):
        """切换配色主题（0 青蓝 / 1 熔金 / 2 翠绿 / 3 绯红）"""
        i = int(i) % len(THEMES)
        if i == self.theme:
            return
        self.theme = i
        t = THEMES[i]
        self.pal = make_palette(t[1], t[2], 0.80, 1.0)
        self.pal2 = make_palette(t[3], t[4], 0.75, 1.0)
        self.pal_freq = make_palette(t[5], t[6], 0.90, 1.0)
        self.pal_dim = dim_palette(self.pal, 0.22)
        self.pal_dim2 = dim_palette(self.pal, 0.45)
        self.pal2_dim = dim_palette(self.pal2, 0.22)
        self.dim_line = dim_palette(self.pal, 0.55)
        self.accent_h = t[7]
        self.accent = hsv(t[7], 0.85, 1.0)
        self.accent2 = tuple(int(v * 0.55) for v in self.accent)

    def feed(self, wave, wl, wr, dt):
        # 静音检测：长时间没声音时叠一层极弱的"呼吸"信号，避免桌面纯黑
        rms = float(np.sqrt(np.mean(np.square(wave[-2048:]))))
        if rms < 0.0016:
            self.silence += dt
        else:
            self.silence = 0.0
        if self.silence > 0.9 and self.breathe:
            n = wave.size
            tt = np.arange(n, dtype=np.float32) / SR + self.t
            amp = 0.012 + 0.005 * math.sin(2 * math.pi * 0.18 * self.t)
            fake = amp * np.sin(2 * math.pi * 110 * tt) * (0.55 + 0.45 * np.sin(2 * math.pi * 0.13 * tt))
            fake += amp * 0.55 * np.sin(2 * math.pi * 220 * tt + 1.0)
            fake += amp * 0.28 * np.sin(2 * math.pi * 330 * tt + 2.2)
            wave = wave + fake.astype(np.float32)
            wl = wl + fake.astype(np.float32)
            wr = wr + fake.astype(np.float32)
        elif self.silence > 0.9:
            # 不开休眠：静音就彻底静止，不画任何假波形
            wave = np.zeros_like(wave)
            wl = np.zeros_like(wl)
            wr = np.zeros_like(wr)
        self.wave, self.wl, self.wr = wave, wl, wr
        self.dt = dt

        # 波形也不封顶：按实际峰值线性铺到边缘（只有超过满幅才收，防止溢出窗口）
        pk = float(np.max(np.abs(wave))) if wave.size else 0.0
        if self.silence > 0.9:
            self.wgain += (1.0 - self.wgain) * 0.10
        elif pk > 1e-4:
            target = min(9.0, 0.95 / pk)
            self.wgain += (target - self.wgain) * 0.05
        self.wn = np.clip(wave * self.wgain, -1.0, 1.0).astype(np.float32)
        self.wln = np.clip(wl * self.wgain, -1.0, 1.0).astype(np.float32)
        self.wrn = np.clip(wr * self.wgain, -1.0, 1.0).astype(np.float32)

        self.spec = self.analyzer.update(wave, dt)
        self.peak = self.analyzer.peak
        self.level = self.analyzer.level

    def pal_at(self, f):
        return self.pal[min(255, max(0, int(f * 255)))]


# --------------------------------------------------------------------------
# Windows 壁纸层挂载
# --------------------------------------------------------------------------
user32 = ctypes.windll.user32
# 32 位 Python 的 user32 没有 SetWindowLongPtrW（那是 64 位专用导出），
# 32 位系统上要退回 SetWindowLongW，否则一进来就 AttributeError。
if ctypes.sizeof(ctypes.c_void_p) == 8:
    _GetWL, _SetWL, _LPTR = user32.GetWindowLongPtrW, user32.SetWindowLongPtrW, ctypes.c_longlong
else:
    _GetWL, _SetWL, _LPTR = user32.GetWindowLongW, user32.SetWindowLongW, ctypes.c_long
_GetWL.argtypes = [wintypes.HWND, ctypes.c_int]
_GetWL.restype = _LPTR
_SetWL.argtypes = [wintypes.HWND, ctypes.c_int, _LPTR]
_SetWL.restype = _LPTR
user32.GetWindowLongPtrW = _GetWL
user32.SetWindowLongPtrW = _SetWL
user32.SetParent.argtypes = [wintypes.HWND, wintypes.HWND]
user32.SetParent.restype = wintypes.HWND
user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, ctypes.c_uint]
user32.SetWindowPos.restype = wintypes.BOOL
user32.FindWindowW.restype = ctypes.c_void_p
user32.FindWindowExW.restype = ctypes.c_void_p
user32.FindWindowExW.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p]

GWL_STYLE, GWL_EXSTYLE = -16, -20
WS_CHILD, WS_VISIBLE, WS_POPUP = 0x40000000, 0x10000000, 0x80000000
WS_EX_TRANSPARENT, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW = 0x20, 0x08000000, 0x80
HWND_TOP = 0
SWP_SHOWWINDOW = 0x0040


# Win7 / Vista 没有 WorkerW 壁纸层，挂载方式换成 Progman 方案；
# 新系统上设环境变量 AWW_MOUNT_LEGACY=1 也能强制走这条老路径（方便验证）
try:
    _WV = sys.getwindowsversion()
except Exception:
    _WV = None
LEGACY_MOUNT = (os.environ.get("AWW_MOUNT_LEGACY") == "1") or (_WV is not None and _WV < (6, 2))


def find_workerw():
    """找到承载桌面图标的那层 WorkerW；Win7 / Vista 没有 WorkerW，桌面就是 Progman 本身"""
    progman = user32.FindWindowW("Progman", None)
    if LEGACY_MOUNT:
        sv = user32.FindWindowExW(progman, 0, "SHELLDLL_DefView", None) if progman else 0
        log("兼容挂载: Progman=%s DefView=%s" % (progman, sv))
        return progman, sv
    res = ctypes.c_ulong()
    if progman:
        # 让资源管理器把桌面拆成 Progman + WorkerW
        user32.SendMessageTimeoutW(progman, 0x052C, 0, 0, 0, 1000, ctypes.byref(res))
        user32.SendMessageTimeoutW(progman, 0x052C, 0x0D, 0, 0, 1000, ctypes.byref(res))
        user32.SendMessageTimeoutW(progman, 0x052C, 0x0D, 1, 0, 1000, ctypes.byref(res))
    found = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def cb(hwnd, lparam):
        sv = user32.FindWindowExW(hwnd, 0, "SHELLDLL_DefView", None)
        if sv:
            w = user32.FindWindowExW(None, hwnd, "WorkerW", None)
            found.append((hwnd, sv, w))
        return True

    user32.EnumWindows(cb, 0)
    for host, sv, w in found:
        if w:
            return w, sv
    # 没有独立 WorkerW 时退回 Progman 本身
    return progman, found[0][1] if found else 0


def attach_to_desktop(hwnd, W, H):
    """把窗口塞进壁纸层，返回 (是否成功, 说明)"""
    try:
        workerw, defview = find_workerw()
        if not workerw:
            return False, "找不到 WorkerW"
        old = user32.GetWindowLongPtrW(hwnd, GWL_STYLE)
        user32.SetWindowLongPtrW(hwnd, GWL_STYLE, (old & ~WS_POPUP) | WS_CHILD | WS_VISIBLE)
        ex = user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
        user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE,
                                 ex | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW)
        if not user32.SetParent(hwnd, workerw):
            return False, "SetParent 失败"
        # 放到桌面图标窗口（DefView）下方：既当壁纸，又不吃鼠标点击
        insert_after = defview if defview else HWND_TOP
        user32.SetWindowPos(hwnd, insert_after, 0, 0, W, H, SWP_SHOWWINDOW)
        log("壁纸层挂载成功 workerw=%s defview=%s" % (workerw, defview))
        return True, "已挂到底层壁纸"
    except Exception as e:
        log("壁纸层挂载异常: " + traceback.format_exc())
        return False, "%s: %s" % (type(e).__name__, e)


def detach_from_desktop(hwnd):
    try:
        user32.SetParent(hwnd, None)
    except Exception:
        pass


# --------------------------------------------------------------------------
# 全局热键（壁纸模式下窗口收不到键盘，用系统热键兜底）
# --------------------------------------------------------------------------
MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_NOREPEAT = 0x0001, 0x0002, 0x0004, 0x4000
try:
    _WVER = sys.getwindowsversion()
    if (_WVER.major, _WVER.minor) < (6, 1):
        MOD_NOREPEAT = 0          # Vista 不支持 MOD_NOREPEAT，带上会注册失败
except Exception:
    pass
WM_HOTKEY = 0x0312


class HotkeyThread(threading.Thread):
    daemon = True

    def __init__(self, out_queue):
        super().__init__(name="HotkeyThread")
        self.q = out_queue
        self.ids = {}
        self.ok = False
        self.mod_used = MOD_CONTROL | MOD_ALT | MOD_NOREPEAT

    def _reg(self, hid, vk):
        # 有的机器上 Ctrl+Alt+某键被驱动 / 输入法 / 远控软件整族占着，
        # 于是按 Ctrl+Alt → Ctrl+Alt(无 NOREPEAT) → Ctrl+Shift → Ctrl+Alt+Shift 逐级降级，
        # 只要有一档能注上，功能键就还能用。
        for mod in (MOD_CONTROL | MOD_ALT | MOD_NOREPEAT,
                    MOD_CONTROL | MOD_ALT,
                    MOD_CONTROL | MOD_SHIFT,
                    MOD_CONTROL | MOD_SHIFT | MOD_ALT):
            if user32.RegisterHotKey(None, hid, mod, vk):
                self.ids[hid] = vk
                self.mod_used = mod
                return True
        return False

    def run(self):
        try:
            self._reg(1, 0x51)      # Ctrl+Alt+Q 退出
            self._reg(2, 0x25)      # Ctrl+Alt+Left
            self._reg(3, 0x27)      # Ctrl+Alt+Right
            self._reg(4, 0x48)      # Ctrl+Alt+H
            self._reg(5, 0x20)      # Ctrl+Alt+Space
            self._reg(6, 0x26)      # Ctrl+Alt+Up    上一套配色
            self._reg(7, 0x28)      # Ctrl+Alt+Down  下一套配色
            self._reg(8, 0x49)      # Ctrl+Alt+I     待机呼吸 开/关
            for d in range(10):
                vk = 0x31 + d
                self._reg(10 + d, vk)
            self.ok = bool(self.ids)
            _mn = {MOD_CONTROL | MOD_ALT: "Ctrl+Alt",
                   MOD_CONTROL | MOD_SHIFT: "Ctrl+Shift",
                   MOD_CONTROL | MOD_SHIFT | MOD_ALT: "Ctrl+Alt+Shift"}
            log("注册热键: 成功 %d 个 [%s]，组合 %s"
                % (len(self.ids), ",".join(map(str, self.ids.values())),
                   _mn.get(self.mod_used & ~MOD_NOREPEAT, "?")))
            if len(self.ids) <= 6:
                log("提示: 部分热键被其他软件占用，顶部选择条可以完成全部操作")
            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY:
                    self.q.put(int(msg.wParam))
        except Exception:
            log("热键线程异常: " + traceback.format_exc())


# --------------------------------------------------------------------------
# 渲染
# --------------------------------------------------------------------------
def draw_hud(S, idx, name, alpha, show_hint, args):
    if alpha <= 3:
        return
    W, H = S.W, S.H
    txt = "%02d/%d   %s" % (idx + 1, len(STYLES), name)
    t1 = S.font_m.render(txt, True, (225, 240, 250))
    t1.set_alpha(alpha)
    x = W - t1.get_width() - 28
    y = H - t1.get_height() - 30
    S.surf.blit(t1, (x, y))
    if show_hint:
        hint = "←/→ 换样式  ↑/↓ 换配色  I 待机呼吸  S 截图  H 隐藏  ESC 退出"
        t2 = S.font_s.render(hint, True, (120, 140, 155))
        t2.set_alpha(alpha)
        S.surf.blit(t2, (x + t1.get_width() - t2.get_width(), y - 24))
    # 音量条
    bwid = 120
    bx = x + t1.get_width() - bwid
    by = y + t1.get_height() + 8
    pygame.draw.rect(S.surf, (30, 34, 40), (bx, by, bwid, 3))
    pygame.draw.rect(S.surf, (0, 200, 200), (bx, by, int(bwid * min(1.0, S.level)), 3))


def run(args):
    pygame.init()
    pygame.font.init()
    info = pygame.display.Info()
    W, H = info.current_w, info.current_h

    font_path = None
    for cand in ("C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/msyhbd.ttc",
                 "C:/Windows/Fonts/simhei.ttf", "C:/Windows/Fonts/arial.ttf"):
        if os.path.exists(cand):
            font_path = cand
            break

    flags = pygame.NOFRAME
    surf = pygame.display.set_mode((W, H), flags)
    pygame.display.set_caption("桌面音频波形壁纸")
    overlay = pygame.Surface((W, H), pygame.SRCALPHA)
    font_s = pygame.font.Font(font_path, max(12, int(H / 72)))
    font_m = pygame.font.Font(font_path, max(16, int(H / 46)))

    engine = AudioEngine(force_demo=args.demo)
    engine.start()

    S = Scene(surf, font_s, font_m, overlay)
    S.W, S.H = W, H

    hwnd = pygame.display.get_wm_info()["window"]
    attached = False
    if not args.window:
        attached, why = attach_to_desktop(hwnd, W, H)
        log("壁纸模式: %s (%s)" % (attached, why))
        if not attached:
            # 退化为普通全屏窗口
            user32.SetWindowPos(hwnd, -1, 0, 0, W, H, SWP_SHOWWINDOW)
    else:
        user32.SetWindowPos(hwnd, -1, 0, 0, W, H, SWP_SHOWWINDOW)

    hkq = queue.Queue()
    hk = HotkeyThread(hkq)
    hk.start()

    cmdq = queue.Queue()
    srv = CmdServer(cmdq)
    srv.start()
    panel = start_panel() if not args.no_panel else None

    idx = max(0, min(len(STYLES) - 1, args.style - 1)) if args.style else 0
    log("挂载模式: %s" % ("兼容 Progman（Win7 / Vista）" if LEGACY_MOUNT else "WorkerW（Win8 以上）"))
    idle_breathe = not args.no_idle
    cfg = load_config()
    autostart_on = bool(cfg.get("autostart", 1))
    apply_autostart(autostart_on)
    S.breathe = idle_breathe
    S.set_theme(idx // PER_PAGE)
    autoplay = args.autoplay
    auto_t = 0.0
    auto_period = args.autoplay_sec
    hud_until = time.time() + 6.0
    hud_always = args.hud
    last_state = None
    clock = pygame.time.Clock()
    t0 = time.time()
    frame = 0
    running = True
    last = time.time()

    while running:
        now = time.time()
        dt = max(1e-3, min(0.2, now - last))
        last = now
        S.t = now - t0

        for e in pygame.event.get():
            if e.type == pygame.QUIT:
                running = False
            elif e.type == pygame.KEYDOWN:
                k = e.key
                if k == pygame.K_ESCAPE:
                    running = False
                elif k in (pygame.K_RIGHT, pygame.K_PAGEDOWN):
                    idx = (idx + 1) % len(STYLES)
                    hud_until = now + 4
                elif k in (pygame.K_LEFT, pygame.K_PAGEUP):
                    idx = (idx - 1) % len(STYLES)
                    hud_until = now + 4
                elif k in (pygame.K_UP, pygame.K_DOWN):
                    step = -1 if k == pygame.K_UP else 1
                    page = (idx // PER_PAGE + step) % len(THEMES)
                    idx = page * PER_PAGE + (idx % PER_PAGE)
                    hud_until = now + 4
                elif pygame.K_1 <= k <= pygame.K_9:
                    idx = min(len(STYLES) - 1, (idx // PER_PAGE) * PER_PAGE + (k - pygame.K_1))
                    hud_until = now + 4
                elif k == pygame.K_0:
                    idx = min(len(STYLES) - 1, (idx // PER_PAGE) * PER_PAGE + 9)
                    hud_until = now + 4
                elif pygame.K_F1 <= k <= pygame.K_F6:
                    idx = min(len(STYLES) - 1,
                              (idx // PER_PAGE) * PER_PAGE + 10 + (k - pygame.K_F1))
                    hud_until = now + 4
                elif k == pygame.K_i:
                    idle_breathe = not idle_breathe
                    S.breathe = idle_breathe
                    hud_until = now + 4
                elif k == pygame.K_h:
                    hud_always = not hud_always
                    hud_until = now + 4
                elif k == pygame.K_SPACE:
                    autoplay = not autoplay
                    auto_t = 0.0
                    hud_until = now + 4
                elif k == pygame.K_s:
                    os.makedirs(SHOT_DIR, exist_ok=True)
                    p = os.path.join(SHOT_DIR, time.strftime("shot_%Y%m%d_%H%M%S.png"))
                    pygame.image.save(surf, p)
                    log("截图: " + p)

        # 全局热键
        while True:
            try:
                hid = hkq.get_nowait()
            except queue.Empty:
                break
            if hid == 1:
                running = False
            elif hid == 2:
                idx = (idx - 1) % len(STYLES)
                hud_until = now + 4
            elif hid == 3:
                idx = (idx + 1) % len(STYLES)
                hud_until = now + 4
            elif hid == 4:
                hud_always = not hud_always
                hud_until = now + 4
            elif hid == 5:
                autoplay = not autoplay
                auto_t = 0.0
            elif hid == 6:
                page = (idx // PER_PAGE - 1) % len(THEMES)
                idx = page * PER_PAGE + (idx % PER_PAGE)
                hud_until = now + 4
            elif hid == 7:
                page = (idx // PER_PAGE + 1) % len(THEMES)
                idx = page * PER_PAGE + (idx % PER_PAGE)
                hud_until = now + 4
            elif hid == 8:
                idle_breathe = not idle_breathe
                S.breathe = idle_breathe
                hud_until = now + 4
                log("待机呼吸: %s" % ("开" if idle_breathe else "关"))
            elif 10 <= hid <= 19:
                d = hid - 10
                d = d if d < 9 else 9
                idx = min(len(STYLES) - 1, (idx // PER_PAGE) * PER_PAGE + d)
                hud_until = now + 4

        # 顶部样式选择条发来的命令
        while True:
            try:
                cmd = cmdq.get_nowait().upper()
            except queue.Empty:
                break
            if cmd.startswith("STYLE"):
                try:
                    n = int(cmd.split()[1]) - 1
                except Exception:
                    continue
                idx = max(0, min(len(STYLES) - 1, n))
                hud_until = now + 3
            elif cmd == "AUTO":
                autoplay = not autoplay
                auto_t = 0.0
            elif cmd == "HUD":
                hud_always = not hud_always
            elif cmd == "IDLE":
                idle_breathe = not idle_breathe
                S.breathe = idle_breathe
                hud_until = now + 3
                log("待机呼吸: %s" % ("开" if idle_breathe else "关"))
            elif cmd == "AUTOSTART":
                autostart_on = not autostart_on
                save_config({"autostart": autostart_on})
                apply_autostart(autostart_on)
                hud_until = now + 4
            elif cmd == "QUIT":
                running = False

        if autoplay:
            auto_t += dt
            if auto_t >= auto_period:
                auto_t = 0.0
                idx = (idx + 1) % len(STYLES)
                hud_until = now + 3

        wave, wl, wr = engine.snapshot()
        S.feed(wave, wl, wr, dt)

        S.set_theme(idx // PER_PAGE)
        surf.fill(BLACK)
        try:
            STYLES[idx][1](S)
        except Exception:
            log("样式 %d 绘制异常: %s" % (idx + 1, traceback.format_exc()))

        alpha = 255 if hud_always else max(0, min(255, int((hud_until - now) * 90)))
        draw_hud(S, idx, STYLES[idx][0], alpha, alpha > 120, args)

        pygame.display.flip()
        clock.tick(args.fps)
        frame += 1
        st = (idx, autoplay, idle_breathe, autostart_on)
        if st != last_state:
            last_state = st
            write_state(idx, autoplay, idle_breathe, autostart_on)
        if frame == 300:
            log("性能: %.1f fps, 挂载=%s, 音频=%s(%s)"
                % (clock.get_fps(), attached, engine.mode, engine.device))

    engine.running = False
    srv.running = False
    if panel is not None:
        # onefile 的 exe 会再开一个子进程跑面板脚本，只 terminate 父进程会留下"幽灵面板"，
        # 这里按进程树整组结束。
        try:
            subprocess.call(["taskkill", "/PID", str(panel.pid), "/T", "/F"],
                            creationflags=0x08000000,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            try:
                panel.terminate()
            except Exception:
                pass
    try:
        pygame.quit()
    except Exception:
        pass
    restore_desktop()
    log("退出")
    # 32 位下偶尔会卡在音频 / SDL 收尾里出不来（进程残留、壁纸窗口不放），
    # 这里直接终结进程，保证退出后什么都不留。
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:
        pass
    _exit_clean()
    os._exit(0)


def render_shots(out_dir, style_list, frames=70, size=(1920, 1080)):
    """离屏渲染静帧，便于检查 16 种样式（用演示信号喂数据）"""
    os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
    pygame.init()
    pygame.font.init()
    W, H = size
    surf = pygame.display.set_mode((W, H))
    overlay = pygame.Surface((W, H), pygame.SRCALPHA)
    fp = "C:/Windows/Fonts/msyh.ttc"
    if not os.path.exists(fp):
        fp = None
    font_s = pygame.font.Font(fp, 16)
    font_m = pygame.font.Font(fp, 24)
    S = Scene(surf, font_s, font_m, overlay)
    eng = AudioEngine(force_demo=True)
    os.makedirs(out_dir, exist_ok=True)
    for si in style_list:
        S2 = Scene(surf, font_s, font_m, overlay)
        S2.set_theme(si // PER_PAGE)
        eng._demo_t = 1.7
        for f in range(frames):
            mono, l, r = eng._demo_chunk()
            eng._push(mono, l, r)
            w, wl, wr = eng.snapshot()
            S2.t = f / 50.0
            S2.feed(w, wl, wr, 1 / 50.0)
            surf.fill(BLACK)
            STYLES[si][1](S2)
        p = os.path.join(out_dir, "style_%02d.png" % (si + 1))
        pygame.image.save(surf, p)
        print("saved", p)
    pygame.quit()


def pid_alive(pid):
    try:
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
        if h:
            ctypes.windll.kernel32.CloseHandle(h)
            return True
    except Exception:
        pass
    return False


def write_pid():
    try:
        with open(PID_PATH, "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
    except Exception:
        pass


def clear_pid():
    try:
        if os.path.exists(PID_PATH):
            os.remove(PID_PATH)
    except Exception:
        pass


def another_instance_running():
    try:
        if not os.path.exists(PID_PATH):
            return False
        with open(PID_PATH, "r", encoding="utf-8") as f:
            pid = int(f.read().strip())
        if pid == os.getpid():
            return False
        return pid_alive(pid)
    except Exception:
        return False


# --------------------------------------------------------------------------
# 与顶部样式选择条通信
# --------------------------------------------------------------------------
class CmdServer(threading.Thread):
    """本地 TCP 命令口：样式选择条点一下就发一条命令过来"""
    daemon = True

    def __init__(self, out_queue, port=CMD_PORT):
        super().__init__(name="CmdServer")
        self.q = out_queue
        self.port = port
        self.running = True
        self.ok = False
        self.sock = None

    def run(self):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("127.0.0.1", self.port))
            s.listen(4)
            s.settimeout(0.5)
            self.sock = s
            self.ok = True
            log("控制条命令端口 %d 就绪" % self.port)
            while self.running:
                try:
                    conn, _ = s.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                data = ""
                try:
                    conn.settimeout(1.0)
                    data = conn.recv(128).decode("utf-8", "ignore").strip()
                except Exception:
                    pass
                finally:
                    try:
                        conn.close()
                    except Exception:
                        pass
                if data:
                    self.q.put(data)
        except Exception:
            log("控制端口启动失败: " + traceback.format_exc())
        finally:
            try:
                if self.sock:
                    self.sock.close()
            except Exception:
                pass


# --------------------------------------------------------------------------
# 干净退出：onefile 的父进程（PyInstaller bootloader）个别环境不跟着退，
# 会留一个同名的 exe 在任务管理器里，这里校验名字后手动结束它。
# --------------------------------------------------------------------------
def _exit_clean():
    try:
        if not getattr(sys, "frozen", False):
            return
        ppid = int(os.getppid())
        if ppid <= 0 or ppid == os.getpid():
            return
        my = os.path.basename(sys.executable).lower()
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, ppid)          # QUERY_LIMITED_INFORMATION
        if not h:
            return
        buf = ctypes.create_unicode_buffer(1024)
        size = ctypes.c_uint(1024)
        ok = k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size))
        k32.CloseHandle(h)
        if not ok:
            return
        if os.path.basename(buf.value).lower() != my:
            return                                       # 父进程不是同一份 exe，绝不碰
        hp = k32.OpenProcess(0x0001, False, ppid)        # PROCESS_TERMINATE
        if hp:
            k32.TerminateProcess(hp, 0)
            k32.CloseHandle(hp)
    except Exception:
        pass


# --------------------------------------------------------------------------
# config.ini：开机自启
# --------------------------------------------------------------------------
CONFIG_PATH = os.path.join(APP_DIR, "config.ini")
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "AudiowaveWallpaper"

CONFIG_HEAD = ("; 桌面音频波形壁纸 配置文件（改完重新打开程序生效）\n"
               "; autostart = 1 开机自动启动 / 0 不自动启动\n")


def load_config():
    cfg = {"autostart": 1}
    try:
        if not os.path.exists(CONFIG_PATH):
            with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                f.write(CONFIG_HEAD + "autostart=1\n")
            log("已生成 config.ini（默认开机自启）")
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            for line in f:
                s = line.split(";")[0].strip()
                if "=" not in s:
                    continue
                k, v = s.split("=", 1)
                if k.strip().lower() == "autostart":
                    cfg["autostart"] = 1 if v.strip() in ("1", "true", "on", "yes", "是", "开") else 0
    except Exception:
        log("读 config.ini 失败: " + traceback.format_exc())
    return cfg


def save_config(cfg):
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            f.write(CONFIG_HEAD + "autostart=%d\n" % (1 if cfg.get("autostart") else 0))
    except Exception:
        log("写 config.ini 失败: " + traceback.format_exc())


def autostart_cmd():
    if FROZEN:
        return '"%s"' % os.path.abspath(sys.executable)
    return '"%s" "%s"' % (sys.executable, os.path.abspath(__file__))


def apply_autostart(on):
    """开机自启：写/删 HKCU 的 Run 键（只对打包后的 exe 生效）"""
    if not FROZEN:
        log("源码模式不写开机自启（打包成 exe 后生效）")
        return
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            if on:
                winreg.SetValueEx(k, RUN_NAME, 0, winreg.REG_SZ, autostart_cmd())
            else:
                try:
                    winreg.DeleteValue(k, RUN_NAME)
                except FileNotFoundError:
                    pass
        log("开机自启: %s" % ("开" if on else "关"))
    except Exception:
        log("设置开机自启失败: " + traceback.format_exc())


# --------------------------------------------------------------------------
# 退出时把桌面恢复原样（避免壁纸窗口销毁后留下定格画面）
# --------------------------------------------------------------------------
def get_wallpaper_path():
    try:
        buf = ctypes.create_unicode_buffer(1024)
        if ctypes.windll.user32.SystemParametersInfoW(0x0073, 1024, buf, 0):
            return buf.value
    except Exception:
        pass
    return ""


def restore_desktop():
    """重设当前壁纸并让 Explorer 重绘桌面，退出后不留残影。"""
    try:
        wp = get_wallpaper_path()
        if wp and os.path.exists(wp):
            ctypes.windll.user32.SystemParametersInfoW(0x0014, 0, ctypes.c_wchar_p(wp), 0x01 | 0x02)
        hwnd_prog = ctypes.windll.user32.FindWindowW("Progman", None)
        if hwnd_prog:
            res = ctypes.c_size_t()
            ctypes.windll.user32.SendMessageTimeoutW(
                wintypes.HWND(hwnd_prog), wintypes.UINT(0x0111),
                wintypes.WPARAM(0x7402), wintypes.LPARAM(0),
                wintypes.UINT(0x0002), wintypes.UINT(1200), ctypes.byref(res))
        hd = ctypes.windll.user32.GetDesktopWindow()
        ctypes.windll.user32.RedrawWindow(wintypes.HWND(hd), None, None, 0x0001 | 0x0080 | 0x0100)
        log("已恢复桌面壁纸")
    except Exception:
        log("恢复桌面失败: " + traceback.format_exc())


def write_state(idx, autoplay, breathe=True, autostart=True):
    try:
        with open(STATE_PATH, "w", encoding="utf-8") as f:
            f.write("%d\n%d\n%d\n%d\n" % (idx + 1, 1 if autoplay else 0,
                                         1 if breathe else 0,
                                         1 if autostart else 0))
    except Exception:
        pass


def start_panel():
    """拉起屏幕顶部的样式选择条（独立小进程）"""
    if not os.path.exists(PANEL_SCRIPT):
        log("没有找到 样式控制条.py，跳过顶部选择条")
        return None
    if FROZEN:
        exe = sys.executable
    else:
        exe = sys.executable
        pw = os.path.join(os.path.dirname(exe), "pythonw.exe")
        if os.path.exists(pw):
            exe = pw
    env = dict(os.environ)
    env["AWW_STATE_DIR"] = APP_DIR
    env["AWW_CMD_PORT"] = str(CMD_PORT)
    try:
        p = subprocess.Popen([exe, PANEL_SCRIPT], cwd=APP_DIR,
                             creationflags=0x08000000, env=env)
        log("已启动样式选择条 pid=%s" % p.pid)
        return p
    except Exception:
        log("样式选择条启动失败: " + traceback.format_exc())
        return None


def main():
    ap = argparse.ArgumentParser(description="桌面音频波形壁纸")
    ap.add_argument("--window", action="store_true", help="普通窗口模式，不挂到桌面壁纸层")
    ap.add_argument("--style", type=int, default=0, help="启动时的样式编号 1-60")
    ap.add_argument("--fps", type=int, default=50, help="帧率上限，默认 50")
    ap.add_argument("--demo", action="store_true", help="强制使用内置演示信号")
    ap.add_argument("--autoplay", action="store_true", help="自动轮播样式")
    ap.add_argument("--autoplay-sec", type=float, default=20.0, help="自动轮播间隔秒")
    ap.add_argument("--hud", action="store_true", help="常显样式名与提示")
    ap.add_argument("--no-idle", action="store_true", help="静音时不显示呼吸波形（彻底静止）")
    ap.add_argument("--no-panel", action="store_true", help="不启动屏幕顶部的样式选择条")
    ap.add_argument("--list", action="store_true", help="打印所有样式后退出")
    ap.add_argument("--shots", default="", help="离屏渲染所有样式到指定目录后退出")
    ap.add_argument("--shot-style", type=int, default=0, help="只渲染某一个样式")
    args = ap.parse_args()

    if args.list:
        for i, (n, _) in enumerate(STYLES):
            print("%2d  %s" % (i + 1, n))
        return 0
    if args.shots:
        if args.shot_style:
            lst = [args.shot_style - 1]
        else:
            lst = list(range(len(STYLES)))
        render_shots(args.shots, lst)
        return 0
    if another_instance_running():
        log("已有实例在运行，本次启动取消。若确认已无实例，请删除 wallpaper.pid")
        print("已有壁纸实例在运行（或 wallpaper.pid 残留）。若要重启，请先运行 停止壁纸.bat")
        return 2
    write_pid()
    try:
        return run(args)
    except Exception:
        log("主循环异常: " + traceback.format_exc())
        raise
    finally:
        clear_pid()


if __name__ == "__main__":
    # 冻结版会用 exe 自己当解释器去跑随包的 .py（顶部选择条、文件选择器）
    if len(sys.argv) > 1 and sys.argv[1].lower().endswith(".py") and os.path.exists(sys.argv[1]):
        _sub = sys.argv[1]
        sys.argv = sys.argv[1:]
        import runpy
        runpy.run_path(_sub, run_name="__main__")
        sys.exit(0)
    sys.exit(main())

#!/usr/bin/env python3
"""TikTok account warming engine over ADB.

All interactions are injected as randomized, human-paced touch input:
varied watch times, single/double-tap likes, saves, occasional comments from a
large rotating dictionary, comment reading/scrolling/comment-likes, share-link
copying (clipboard read over binder), micro-pauses, scroll-backs and breaks.

Usable headless (python3 warm.py --minutes 25) or through the Textual GUI
(python3 app.py).
"""

from __future__ import annotations

import argparse
import base64
import io
import random
import re
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

try:
    from PIL import Image
except ImportError:  # Pillow optional: send/link detection falls back to layout coords
    Image = None

SCRIPT_DIR = Path(__file__).resolve().parent

ADB_KEYBOARD_PKG = "com.android.adbkeyboard"
ADB_KEYBOARD_APK = SCRIPT_DIR / "ADBKeyboard.apk"
IME_ADB = "com.android.adbkeyboard/.AdbIME"
IME_GBOARD = (
    "com.google.android.inputmethod.latin/com.android.inputmethod.latin.LatinIME"
)
TIKTOK_PKGS = ("com.zhiliaoapp.musically", "com.ss.android.ugc.trill")

# Layout as screen fractions (measured on 1080x2392 TikTok, feed "Рекомендации").
# Adjust here if TikTok changes its UI on the target device.
LAYOUT = {
    "like": (0.920, 0.604),  # heart, right column
    "comment": (0.920, 0.660),  # comment bubble, right column
    "bookmark": (0.920, 0.729),  # save icon, right column
    "share": (0.920, 0.786),  # share arrow, right column
    "comment_input": (0.420, 0.952),  # "Добавить комментарий..." field
    "comment_send": (0.920, 0.620),  # pink send arrow fallback
    "comment_like_x": 0.811,  # heart column inside the comment sheet
}

EMOJI_SUFFIXES = [
    "🔥",
    "❤️",
    "😍",
    "🥰",
    "✨",
    "👏",
    "💯",
    "😂",
    "😅",
    "🙏",
    "🤩",
    "😻",
    "🙌",
    "👌",
    "💅",
    "🥹",
]

CLIPBOARD_CMD = "service call clipboard 4 s16 com.android.shell s16 null i32 0 i32 0"


def clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


class Stopped(Exception):
    """Raised internally when the stop event fires during a wait."""


@dataclass
class Settings:
    minutes: float = 25.0
    max_videos: int = 0
    seed: int | None = None
    # actions / rates
    like_enabled: bool = True
    like_rate: float = 0.60
    bookmark_enabled: bool = True
    bookmark_rate: float = 0.035
    comment_enabled: bool = True
    comment_rate: float = 0.35
    comment_max: int = 7
    comment_min_gap: float = 150.0
    browse_enabled: bool = True
    browse_rate: float = 0.10
    browse_scroll_min: int = 1
    browse_scroll_max: int = 4
    comment_like_rate: float = 0.35
    links_enabled: bool = True
    link_rate: float = 0.08
    pause_enabled: bool = True
    pause_rate: float = 0.05
    back_enabled: bool = True
    back_rate: float = 0.04
    breaks_enabled: bool = True
    break_every_min: int = 18
    break_every_max: int = 40
    break_min: float = 35.0
    break_max: float = 140.0
    micro_pause_rate: float = 0.10
    links_file: str = str(SCRIPT_DIR / "links.txt")
    comments_file: str = str(SCRIPT_DIR / "comments.txt")


# ---------------------------------------------------------------------------
# Device layer
# ---------------------------------------------------------------------------


class Device:
    def __init__(self, serial: str | None = None):
        self.serial = serial or self._pick_device()
        self.prefix = ["adb", "-s", self.serial]
        self.w, self.h = self._screen_size()
        self.tk_pkg = self._tiktok_pkg()

    @staticmethod
    def _pick_device() -> str:
        out = subprocess.run(
            ["adb", "devices"], capture_output=True, text=True, timeout=15
        ).stdout
        for line in out.splitlines()[1:]:
            parts = line.split()
            if len(parts) >= 2 and parts[1] == "device":
                return parts[0]
        raise RuntimeError("no adb device in 'device' state")

    def sh(self, cmd: str, timeout: int = 25) -> str:
        r = subprocess.run(
            [*self.prefix, "shell", cmd],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return r.stdout

    def _screen_size(self) -> tuple[int, int]:
        out = self.sh("wm size")
        m = re.search(r"Override size: (\d+)x(\d+)", out) or re.search(
            r"Physical size: (\d+)x(\d+)", out
        )
        if not m:
            raise RuntimeError(f"cannot parse screen size from: {out!r}")
        return int(m.group(1)), int(m.group(2))

    def _tiktok_pkg(self) -> str:
        pkgs = self.sh("pm list packages")
        for p in TIKTOK_PKGS:
            if f"package:{p}" in pkgs:
                return p
        raise RuntimeError("TikTok is not installed on the device")

    # -- raw input ------------------------------------------------------
    def tap(self, x: float, y: float, hold_ms: int = 90) -> None:
        """Tap with a realistic press duration (input swipe x y x y dur = hold)."""
        xi, yi = int(round(x)), int(round(y))
        self.sh(f"input swipe {xi} {yi} {xi} {yi} {int(hold_ms)}")

    def swipe(self, x1: float, y1: float, x2: float, y2: float, dur_ms: int) -> None:
        self.sh(
            f"input swipe {int(round(x1))} {int(round(y1))} "
            f"{int(round(x2))} {int(round(y2))} {int(dur_ms)}"
        )

    def key(self, code: int) -> None:
        self.sh(f"input keyevent {code}")

    # -- state ----------------------------------------------------------
    def foreground_pkg(self) -> str:
        out = self.sh("dumpsys activity activities")
        m = re.search(r"ResumedActivity[=:].*?u0 ([\w.]+)/", out)
        return m.group(1) if m else ""

    def ensure_tiktok(self, settle: tuple[float, float] = (4.0, 6.0)) -> None:
        if self.foreground_pkg() not in TIKTOK_PKGS:
            self.sh(f"monkey -p {self.tk_pkg} -c android.intent.category.LAUNCHER 1")
            time.sleep(random.uniform(*settle))

    def wake_if_asleep(self) -> None:
        if "mWakefulness=Awake" in self.sh("dumpsys power"):
            return
        self.key(224)  # KEYCODE_WAKEUP
        time.sleep(0.6)
        self.swipe(self.w * 0.5, self.h * 0.85, self.w * 0.5, self.h * 0.22, 260)
        time.sleep(1.2)

    # -- IME ------------------------------------------------------------
    def ime_set(self, ime: str) -> None:
        self.sh(f"ime set {ime}")

    def ensure_adb_keyboard(self) -> None:
        pkgs = self.sh("pm list packages")
        if f"package:{ADB_KEYBOARD_PKG}" not in pkgs:
            if not ADB_KEYBOARD_APK.exists():
                raise RuntimeError(f"ADBKeyboard.apk missing at {ADB_KEYBOARD_APK}")
            subprocess.run(
                [*self.prefix, "install", "-r", str(ADB_KEYBOARD_APK)],
                capture_output=True,
                text=True,
                timeout=60,
            )
        self.sh(f"ime enable {IME_ADB}")

    def type_unicode(self, text: str) -> None:
        b64 = base64.b64encode(text.encode("utf-8")).decode("ascii")
        self.sh(f"am broadcast -a ADB_INPUT_B64 --es msg {b64}")

    # -- clipboard ------------------------------------------------------
    def clipboard_get(self) -> str | None:
        """Read primary clipboard text via binder (android.content.IClipboard)."""
        out = self.sh(CLIPBOARD_CMD)
        words = []
        for line in out.splitlines():
            m = re.match(r"0x[0-9a-f]+:\s+((?:[0-9a-f]{8}\s+)+)", line)
            if m:
                words += m.group(1).split()
        data = b"".join(bytes.fromhex(w)[::-1] for w in words)
        m = re.search(rb"https?://[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]+", data)
        if not m:
            return None
        return m.group(0).decode("ascii", "ignore").rstrip(").,;")

    # -- screenshots ----------------------------------------------------
    def screencap(self):
        if Image is None:
            return None
        r = subprocess.run(
            [*self.prefix, "exec-out", "screencap", "-p"],
            capture_output=True,
            timeout=15,
        )
        if r.returncode != 0 or not r.stdout:
            return None
        try:
            return Image.open(io.BytesIO(r.stdout)).convert("RGB")
        except Exception:
            return None

    @staticmethod
    def _blue_blobs(img, step: int = 3):
        w, h = img.size
        px = img.load()
        y0, y1 = int(h * 0.62), int(h * 0.92)
        mask = set()
        for y in range(y0, y1, step):
            for x in range(0, w, step):
                r, g, b = px[x, y]
                if b >= 200 and r <= 110 and g <= 175 and (b - r) >= 120:
                    mask.add((x, y))
        seen = set()
        blobs = []
        for p in mask:
            if p in seen:
                continue
            q = deque([p])
            seen.add(p)
            pts = []
            while q:
                cx, cy = q.popleft()
                pts.append((cx, cy))
                for dx in (-step, 0, step):
                    for dy in (-step, 0, step):
                        n = (cx + dx, cy + dy)
                        if n in mask and n not in seen:
                            seen.add(n)
                            q.append(n)
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            cols = [px[x, y] for x, y in pts]
            mean = tuple(sum(c[i] for c in cols) // len(cols) for i in range(3))
            blobs.append(
                {
                    "n": len(pts),
                    "x0": min(xs),
                    "x1": max(xs),
                    "y0": min(ys),
                    "y1": max(ys),
                    "mean": mean,
                    "cx": (min(xs) + max(xs)) // 2,
                    "cy": (min(ys) + max(ys)) // 2,
                }
            )
        return blobs

    def find_link_button(self) -> tuple[float, float] | None:
        """Locate the blue 'Ссылка' (Copy link) icon in the open share sheet."""
        img = self.screencap()
        if img is None:
            return None
        cands = []
        for b in self._blue_blobs(img):
            bw, bh = b["x1"] - b["x0"], b["y1"] - b["y0"]
            if b["n"] < 280 or bw < 85 or bh < 85:
                continue
            if not 0.72 <= (bw / max(1, bh)) <= 1.38:
                continue
            cands.append(b)
        if not cands:
            return None
        # "Ссылка" is the lighter blue circle (#3B7BFF-like); Facebook is a
        # darker blue (#1877F2) and has a clearly lower mean red channel.
        cands.sort(key=lambda b: (b["mean"][0], b["n"]), reverse=True)
        best = cands[0]
        return float(best["cx"]), float(best["cy"])

    def find_send_button(self) -> tuple[float, float] | None:
        """Locate the pink send arrow in the comment sheet by colour."""
        img = self.screencap()
        if img is None:
            return None
        w, h = img.size
        x0, x1 = int(w * 0.78), int(w * 0.995)
        y0, y1 = int(h * 0.52), int(h * 0.70)
        px = img.load()
        pts = []
        for y in range(y0, y1, 2):
            for x in range(x0, x1, 2):
                r, g, b = px[x, y]
                if r >= 195 and g <= 100 and 40 <= b <= 130 and (r - g) >= 110:
                    pts.append((x, y))
        if len(pts) < 40:
            return None
        xs = sorted(p[0] for p in pts)
        ys = sorted(p[1] for p in pts)
        mx, my = xs[len(xs) // 2], ys[len(ys) // 2]
        core = [(x, y) for x, y in pts if abs(x - mx) <= 28 and abs(y - my) <= 28]
        if len(core) < 25:
            return None
        return (
            sum(p[0] for p in core) / len(core),
            sum(p[1] for p in core) / len(core),
        )

    # -- layout recognition ---------------------------------------------
    def detect_icons(self, img=None) -> dict[str, tuple[float, float]] | None:
        """Find the right-hand action column: like, comment, bookmark, share.

        The column's vertical position shifts with caption/search-bar height,
        so fixed screen fractions are unreliable. Icons are large solid
        white/coloured blobs in a narrow right-hand band, evenly spaced; take
        the bottom four (a follow '+', avatar or music disc may sit above/below).
        Returns pixel centres keyed like -> comment -> bookmark -> share.
        """
        if img is None:
            img = self.screencap()
        if img is None:
            return None
        w, h = img.size
        px = img.load()
        step = max(2, int(round(3 * h / 2392)))
        x0, x1 = int(0.88 * w), int(0.975 * w)
        y0, y1 = int(0.48 * h), int(0.85 * h)
        mask = set()
        for y in range(y0, y1, step):
            for x in range(x0, x1, step):
                r, g, b = px[x, y]
                if (
                    (r > 200 and g > 200 and b > 200)
                    or (r >= 190 and g <= 110 and 40 <= b <= 140 and r - g >= 100)
                    or (r > 210 and g > 160 and b < 100 and r - b > 120)
                ):
                    mask.add((x, y))
        if not mask:
            return None
        seen: set = set()
        blobs: list[tuple[float, float]] = []
        for p in mask:
            if p in seen:
                continue
            q = deque([p])
            seen.add(p)
            acc = []
            while q:
                cx, cy = q.popleft()
                acc.append((cx, cy))
                for dx in (-step, 0, step):
                    for dy in (-step, 0, step):
                        n = (cx + dx, cy + dy)
                        if n in mask and n not in seen:
                            seen.add(n)
                            q.append(n)
            if len(acc) < 110:
                continue
            xs = [a[0] for a in acc]
            ys = [a[1] for a in acc]
            bw, bh = max(xs) - min(xs), max(ys) - min(ys)
            if not (0.035 * w <= bw <= 0.125 * w and 0.017 * h <= bh <= 0.035 * h):
                continue
            cx = sum(xs) / len(xs)
            cy = sum(ys) / len(ys)
            if not (0.902 * w <= cx <= 0.949 * w):
                continue
            blobs.append((cx, cy))
        if len(blobs) < 4:
            return None
        blobs.sort(key=lambda b: b[1])
        four = blobs[-4:]
        gaps = [four[i + 1][1] - four[i][1] for i in range(3)]
        if not all(0.052 * h <= g <= 0.072 * h for g in gaps):
            return None
        names = ("like", "comment", "bookmark", "share")
        return {name: (float(cx), float(cy)) for name, (cx, cy) in zip(names, four)}

    def screen_info(self, img=None) -> dict:
        """Classify what's on screen: normal feed card vs promo vs nested page.

        A regular feed video has the right-hand icon column (found dynamically)
        and the bottom nav bar. Series promos keep the bottom bar but have no
        icon column; profile/series/share/comment sheets lose the bottom bar.
        """
        if img is None:
            img = self.screencap()
        if img is None:
            return {
                "ok": False,
                "ready": False,
                "icons": None,
                "on_main": False,
                "nav_white": 0,
                "heart_white": 0,
                "heart_pink": 0,
                "scale": 1.0,
            }
        w, h = img.size
        px = img.load()
        scale = (w * h) / (1080.0 * 2392.0)
        icons = self.detect_icons(img)
        heart_white = heart_pink = 0
        bookmark_yellow = 0
        if icons:
            hx, hy = icons["like"]
            rx, ry = int(0.036 * w), int(0.019 * h)
            for y in range(max(0, int(hy - ry)), min(h, int(hy + ry))):
                for x in range(max(0, int(hx - rx)), min(w, int(hx + rx))):
                    r, g, b = px[x, y]
                    if r > 195 and g > 195 and b > 195:
                        heart_white += 1
                    if r >= 185 and g <= 115 and 30 <= b <= 150 and (r - g) >= 90:
                        heart_pink += 1
            bx, by = icons["bookmark"]
            rx, ry = int(0.036 * w), int(0.019 * h)
            for y in range(max(0, int(by - ry)), min(h, int(by + ry))):
                for x in range(max(0, int(bx - rx)), min(w, int(bx + rx))):
                    r, g, b = px[x, y]
                    if r > 210 and g > 160 and b < 100 and (r - b) > 120:
                        bookmark_yellow += 1
        nav_white = 0
        for y in range(int(0.90 * h), int(0.975 * h), 3):
            for x in range(int(0.02 * w), int(0.98 * w), 4):
                r, g, b = px[x, y]
                if r > 200 and g > 200 and b > 200:
                    nav_white += 1
        on_main = nav_white >= 550 * scale
        return {
            "ok": True,
            "icons": icons,
            "has_icons": icons is not None,
            "on_main": on_main,
            "ready": icons is not None and on_main,
            "nav_white": nav_white,
            "heart_white": heart_white,
            "heart_pink": heart_pink,
            "bookmark_yellow": bookmark_yellow,
            "bookmark_saved": bookmark_yellow >= 1200 * scale,
            "scale": scale,
        }

    @staticmethod
    def heart_liked(info: dict) -> bool | None:
        """True = pink heart, False = white heart, None = not a feed card/unknown."""
        if not info.get("ready"):
            return None
        sc = info.get("scale", 1.0)
        hw, hp = info["heart_white"], info["heart_pink"]
        if hp >= 950 * sc and hw < 1250 * sc:
            return True
        if hw >= 1500 * sc and hp < 650 * sc:
            return False
        return None


# ---------------------------------------------------------------------------
# Comment bank
# ---------------------------------------------------------------------------


class CommentBank:
    def __init__(self, path: str | Path, rng: random.Random):
        self.rng = rng
        lines = []
        p = Path(path)
        if p.exists():
            lines = [
                l.strip()
                for l in p.read_text(encoding="utf-8").splitlines()
                if l.strip()
            ]
        self.lines = lines or [
            "огонь 🔥",
            "как всегда топ",
            "надо попробовать",
            "очень мило",
        ]
        self.recent: list[str] = []
        self.last_idx = -1

    def _has_emoji(self, text: str) -> bool:
        return any(ord(ch) > 0x2000 for ch in text)

    def pick(self) -> str:
        r = self.rng
        pool = [c for c in self.lines if c not in self.recent]
        if not pool:
            self.recent.clear()
            pool = list(self.lines)
        base = r.choice(pool)
        self.recent.append(base)
        if len(self.recent) > 28:
            self.recent.pop(0)
        # light random mutations so repeats never look templated
        u = r.random()
        if u < 0.22 and not self._has_emoji(base):
            base = f"{base} {r.choice(EMOJI_SUFFIXES)}"
        elif u < 0.28 and base and base[-1].isalnum() and not self._has_emoji(base):
            base = base + "!!"
        elif u < 0.31 and not self._has_emoji(base):
            base = base + ")"
        return base


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------


class Engine:
    WATCH_MIX = (
        (0.12, 1.3, 2.8),  # quick flick past
        (0.58, 3.5, 10.5),  # normal watch
        (0.30, 12.0, 34.0),  # actually watching
    )
    COMMENT_LIKE_Y = (0.49, 0.56, 0.63, 0.70, 0.77, 0.84)

    def __init__(
        self,
        device: Device,
        settings: Settings,
        log_cb: Callable[[str, str], None] | None = None,
        stats_cb: Callable[[dict], None] | None = None,
        stop_event: threading.Event | None = None,
    ):
        self.dev = device
        self.s = settings
        self.w, self.h = device.w, device.h
        self.rng = random.Random(settings.seed)
        self.log_cb = log_cb
        self.stats_cb = stats_cb
        self.stop_event = stop_event or threading.Event()
        self.bank = CommentBank(settings.comments_file, self.rng)
        self.stats = {
            "videos": 0,
            "watched_s": 0.0,
            "likes": 0,
            "bookmarks": 0,
            "comments": 0,
            "links": 0,
            "browses": 0,
            "comment_likes": 0,
            "pauses": 0,
            "backs": 0,
            "breaks": 0,
            "started": time.monotonic(),
        }
        self._mood = 1.0
        self._seen_links: set[str] = set()
        self._start_mono = time.monotonic()
        self._deadline = 0.0
        self._no_like_streak = 0
        self._last_comment_t = -1e9

    def _remaining(self) -> float:
        return self._deadline - time.monotonic()

    # -- infra ----------------------------------------------------------
    def log(self, msg: str, kind: str = "info") -> None:
        if self.log_cb:
            self.log_cb(msg, kind)
        else:
            print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)

    def emit_stats(self) -> None:
        self.stats["elapsed_s"] = time.monotonic() - self._start_mono
        if self.stats_cb:
            self.stats_cb(dict(self.stats))

    def rest(self, lo: float, hi: float) -> None:
        """Interruptible random sleep in [lo, hi] seconds."""
        self.wait(self.rng.uniform(lo, hi))

    def wait(self, secs: float) -> None:
        if secs <= 0:
            return
        deadline = time.monotonic() + secs
        while True:
            if self.stop_event.is_set():
                raise Stopped()
            left = deadline - time.monotonic()
            if left <= 0:
                return
            self.stop_event.wait(min(0.2, left))

    def px(
        self, frac_x: float, frac_y: float, sigma: float = 0.008, limit: float = 0.016
    ):
        r = self.rng
        x = (frac_x + clamp(r.gauss(0, sigma), -limit, limit)) * self.w
        y = (frac_y + clamp(r.gauss(0, sigma), -limit, limit)) * self.h
        return clamp(x, 2, self.w - 3), clamp(y, 2, self.h - 3)

    def tap_frac(self, key: str, hold=(55, 130), jitter: float = 0.008) -> None:
        fx, fy = LAYOUT[key]
        x, y = self.px(fx, fy, sigma=jitter)
        self.dev.tap(x, y, int(self.rng.uniform(*hold)))

    # -- gestures -------------------------------------------------------
    def swipe_next(self) -> None:
        r = self.rng
        # start in the open video area, clear of the right icon column,
        # caption links, the bookmark toast and the clipboard overlay
        x1 = r.uniform(0.42, 0.62) * self.w
        x2 = x1 + clamp(r.gauss(0, 22), -55, 55)
        y1 = r.uniform(0.64, 0.72) * self.h
        y2 = max(0.14 * self.h, y1 - r.uniform(0.42, 0.54) * self.h)
        dur = (
            int(r.uniform(420, 680)) if r.random() < 0.16 else int(r.uniform(150, 330))
        )
        self.dev.swipe(x1, y1, x2, y2, dur)

    def swipe_prev(self) -> None:
        r = self.rng
        x1 = r.uniform(0.42, 0.62) * self.w
        x2 = x1 + clamp(r.gauss(0, 20), -50, 50)
        y1 = r.uniform(0.24, 0.34) * self.h
        y2 = min(y1 + r.uniform(0.40, 0.50) * self.h, 0.80 * self.h)
        self.dev.swipe(x1, y1, x2, y2, int(r.uniform(200, 380)))

    def watch_seconds(self) -> float:
        r = self.rng
        u = r.random()
        acc = 0.0
        for prob, lo, hi in self.WATCH_MIX:
            acc += prob
            if u <= acc:
                return r.uniform(lo, hi)
        return r.uniform(3.5, 10.5)

    # -- actions --------------------------------------------------------
    def _heart_tap(self, x: float, y: float) -> None:
        r = self.rng
        self.dev.tap(
            x + r.uniform(-3, 3), y + r.uniform(-3, 3), int(r.uniform(70, 120))
        )

    def _tap_icon(self, name: str, hold=(60, 115)) -> bool:
        """Screenshot, find the live icon column, tap the named icon."""
        info = self.dev.screen_info()
        icons = info.get("icons") if info.get("ready") else None
        if not icons:
            self.log(f"кнопка «{name}» не найдена — пропускаю", "warn")
            return False
        x, y = icons[name]
        self.dev.tap(
            x + self.rng.uniform(-4, 4),
            y + self.rng.uniform(-3, 3),
            int(self.rng.uniform(*hold)),
        )
        return True

    def do_like(self) -> bool:
        """Like the current video, verified by the heart turning pink.

        Returns True only when a new like was registered. Already-liked videos
        are left alone (tapping the heart again would unlike them).
        """
        r, d = self.rng, self.dev
        info = d.screen_info()
        if not info.get("ok"):
            # screenshots unavailable -> legacy blind tap, assume success
            self.tap_frac("like", hold=(60, 115), jitter=0.005)
            self.wait(r.uniform(0.55, 0.95))
            self.stats["likes"] += 1
            self.emit_stats()
            return True
        if not info.get("ready") or not info.get("icons"):
            self.log("лайк: карточка не готова (промо/не лента) — пропускаю", "warn")
            return False
        hx, hy = info["icons"]["like"]
        state = d.heart_liked(info)
        if state is True:
            self.log("лайк: уже лайкнуто — пропускаю", "dim")
            return False
        if state is None:
            self.log("лайк: сердечко не распознано — аккуратно пробую", "warn")

        if r.random() < 0.34:
            # double-tap like on the video (mid-screen, on the video itself)
            x = r.uniform(0.28, 0.70) * self.w
            y = r.uniform(0.32, 0.58) * self.h
            d.tap(x, y, int(r.uniform(42, 78)))
            self.wait(r.uniform(0.075, 0.135))
            d.tap(x + r.uniform(-6, 6), y + r.uniform(-6, 6), int(r.uniform(45, 80)))
            self.log("лайк: двойной тап по видео", "like")
        else:
            d.tap(hx + r.uniform(-5, 5), hy + r.uniform(-4, 4), int(r.uniform(60, 115)))
            self.log("лайк: тап по сердечку", "like")
        self.wait(r.uniform(0.55, 0.95))

        info2 = d.screen_info()
        state2 = d.heart_liked(info2)
        if state2 is True:
            self.stats["likes"] += 1
            self.emit_stats()
            return True

        # not confirmed (missed tap, or we toggled an actually-liked heart off)
        self.log("сердечко не загорелось — делаю точный тап", "warn")
        self.wait(r.uniform(0.25, 0.55))
        icons2 = info2.get("icons") if info2.get("ready") else None
        tx, ty = icons2["like"] if icons2 else (hx, hy)
        self._heart_tap(tx, ty)
        self.wait(r.uniform(0.6, 1.0))
        info3 = d.screen_info()
        state3 = d.heart_liked(info3)
        if state3 is False:
            # one more correction: very occasionally the ripple ate the tap
            self.log("всё ещё не лайк — последняя попытка", "warn")
            self.wait(r.uniform(0.3, 0.6))
            icons3 = info3.get("icons") if info3.get("ready") else None
            tx, ty = icons3["like"] if icons3 else (hx, hy)
            self._heart_tap(tx, ty)
            self.wait(r.uniform(0.6, 1.0))
            info3 = d.screen_info()
            state3 = d.heart_liked(info3)
        if state3 is False:
            self.log("лайк не зарегистрировался", "warn")
            return False
        self.stats["likes"] += 1
        self.emit_stats()
        return True

    def do_bookmark(self) -> None:
        info = self.dev.screen_info()
        icons = info.get("icons") if info.get("ready") else None
        if not icons:
            self.log("сохранение: кнопка не найдена — пропускаю", "warn")
            return
        if info.get("bookmark_saved"):
            self.log("сохранение: уже в закладках — пропускаю", "dim")
            return
        x, y = icons["bookmark"]
        self.dev.tap(
            x + self.rng.uniform(-4, 4),
            y + self.rng.uniform(-3, 3),
            int(self.rng.uniform(55, 120)),
        )
        self.stats["bookmarks"] += 1
        self.emit_stats()
        self.log("сохранение в закладки", "save")
        # let the "Сохранено · Коллекции" toast play out before any next gesture
        self.rest(1.6, 2.4)

    def maybe_pause_video(self) -> float:
        r = self.rng
        x, y = r.uniform(0.30, 0.70) * self.w, r.uniform(0.38, 0.58) * self.h
        self.dev.tap(x, y, int(r.uniform(60, 110)))
        paused = r.uniform(1.2, 4.8)
        self.wait(paused)
        self.dev.tap(
            x + r.uniform(-14, 14), y + r.uniform(-14, 14), int(r.uniform(60, 110))
        )
        self.stats["pauses"] += 1
        self.log(f"пауза видео на {paused:.1f}с", "pause")
        return paused

    def copy_link(self) -> str | None:
        r, d = self.rng, self.dev
        if not self._tap_icon("share", hold=(55, 120)):
            return None
        self.log("копирование ссылки: открываю «Поделиться»", "link")
        self.rest(1.6, 2.4)
        pt = d.find_link_button()
        if pt is None:
            self.rest(0.8, 1.0)
            pt = d.find_link_button()
        if pt is None:
            self.log("кнопка «Ссылка» не найдена — закрываю шторку", "warn")
            d.key(4)
            self.rest(0.7, 1.2)
            d.ensure_tiktok()
            return None
        self.rest(0.25, 0.7)
        d.tap(
            pt[0] + r.uniform(-4, 4), pt[1] + r.uniform(-4, 4), int(r.uniform(60, 110))
        )
        self.rest(1.0, 1.5)
        url = d.clipboard_get()
        self.rest(2.8, 3.8)  # let the Android clipboard preview overlay disappear
        if not url or "tiktok.com" not in url:
            self.log(f"ссылка не прочиталась из буфера ({url!r})", "warn")
            return None
        if url not in self._seen_links:
            self._seen_links.add(url)
            self.stats["links"] += 1
            try:
                with open(self.s.links_file, "a", encoding="utf-8") as f:
                    f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}\t{url}\n")
            except OSError as e:
                self.log(f"не смог записать links.txt: {e}", "error")
            self.emit_stats()
            self.log(f"ссылка скопирована: {url}", "link")
        else:
            self.log(f"ссылка уже была: {url}", "dim")
        return url

    def _comment_scroll(self) -> None:
        r = self.rng
        x = r.uniform(0.40, 0.62) * self.w
        y1 = r.uniform(0.72, 0.84) * self.h
        y2 = max(0.34 * self.h, y1 - r.uniform(0.14, 0.28) * self.h)
        dur = int(r.uniform(240, 520))
        self.dev.swipe(x, y1, x, y2, dur)

    def _like_random_comment(self) -> bool:
        r = self.rng
        if r.random() >= self.s.comment_like_rate:
            return False
        y = r.choice(self.COMMENT_LIKE_Y) * self.h + r.uniform(-14, 14)
        x = LAYOUT["comment_like_x"] * self.w + r.uniform(-9, 9)
        self.dev.tap(x, y, int(r.uniform(55, 110)))
        self.stats["comment_likes"] += 1
        self.emit_stats()
        self.log("лайк комментария", "like")
        self.rest(0.35, 0.9)
        return True

    def browse_comments(self) -> None:
        r, d = self.rng, self.dev
        if not self._tap_icon("comment", hold=(55, 120)):
            return
        self.rest(1.1, 2.4)
        n = r.randint(self.s.browse_scroll_min, self.s.browse_scroll_max)
        self.log(f"читаю комментарии ({n} прокруток)", "comment")
        for _ in range(n):
            self._comment_scroll()
            self.rest(0.8, 2.2)
            self._like_random_comment()
        # close the sheet; if a nested view opened, one more BACK settles it
        for _ in range(3):
            d.key(4)
            self.rest(0.9, 1.4)
            info = d.screen_info()
            if info.get("ready"):
                break
        d.ensure_tiktok()
        self.stats["browses"] += 1
        self.emit_stats()

    def post_comment(self, text: str) -> bool:
        r, d = self.rng, self.dev
        if not self._tap_icon("comment", hold=(55, 120)):
            return False
        self.rest(1.1, 2.6)
        # sometimes read existing comments before writing
        for _ in range(r.choice([0, 0, 1, 1, 2])):
            self._comment_scroll()
            self.rest(0.8, 2.0)
        # switch to the invisible ADB keyboard BEFORE focusing the field
        d.ime_set(IME_ADB)
        self.rest(0.35, 0.7)
        self.tap_frac("comment_input", hold=(65, 130), jitter=0.006)
        self.rest(0.7, 1.5)
        d.type_unicode(text)
        self.rest(0.6, 1.4)
        send = d.find_send_button() or (
            LAYOUT["comment_send"][0] * self.w,
            LAYOUT["comment_send"][1] * self.h,
        )
        self.rest(0.3, 0.9)
        d.tap(
            send[0] + r.uniform(-3, 3),
            send[1] + r.uniform(-3, 3),
            int(r.uniform(60, 115)),
        )
        self.rest(1.8, 3.2)
        d.ime_set(IME_GBOARD)
        self.rest(0.3, 0.6)
        for _ in range(3):
            d.key(4)
            self.rest(0.9, 1.5)
            info = d.screen_info()
            if info.get("ready"):
                break
        d.ensure_tiktok()
        self.stats["comments"] += 1
        self.emit_stats()
        self.log(f"комментарий: «{text}»", "comment")
        return True

    # -- loop -----------------------------------------------------------
    def _eligible_comment(
        self, frame_idx: int, liked: set[int], commented: set[int], t: float
    ) -> bool:
        s = self.s
        return (
            s.comment_enabled
            and self.stats["comments"] < s.comment_max
            and frame_idx not in commented
            and (t - self._last_comment_t) >= s.comment_min_gap
        )

    def _choose_actions(
        self, frame_idx: int, liked: set[int], commented: set[int]
    ) -> list[str]:
        """Pick a random action combo for this video: none / one / several."""
        a, r = self.s, self.rng
        now = time.monotonic()
        rem = self._remaining()
        eligible: dict[str, float] = {}
        if a.like_enabled and frame_idx not in liked:
            p = a.like_rate * self._mood
            if self._no_like_streak >= 2:
                p = max(p, 0.93)  # active warmer: never 3 videos in a row unloved
            eligible["like"] = clamp(p, 0.0, 0.97)
        if a.bookmark_enabled:
            eligible["save"] = clamp(a.bookmark_rate, 0.0, 0.97)
        if a.links_enabled and rem > 14:
            eligible["link"] = clamp(a.link_rate * self._mood, 0.0, 0.97)
        if self._eligible_comment(frame_idx, liked, commented, now) and rem > 28:
            eligible["comment"] = clamp(a.comment_rate * self._mood, 0.0, 0.95)

        chosen = [k for k, p in eligible.items() if r.random() < p]
        # browsing comments is its own independent chance (unless we're posting)
        if (
            "comment" not in chosen
            and a.browse_enabled
            and frame_idx not in commented
            and rem > 16
        ):
            eligible["browse"] = clamp(a.browse_rate * self._mood, 0.0, 0.95)
            if r.random() < eligible["browse"]:
                chosen.append("browse")
        # sprinkle extra combos: sometimes a second action rides along
        if len(chosen) == 1 and r.random() < 0.30:
            others = [k for k in eligible if k not in chosen]
            if others:
                weights = [max(0.01, eligible[k]) for k in others]
                chosen.append(r.choices(others, weights=weights, k=1)[0])
        return chosen

    def _execute(
        self, act: str, frame_idx: int, liked: set[int], commented: set[int]
    ) -> None:
        if act == "like":
            self.do_like()
            liked.add(frame_idx)
            self.rest(0.35, 1.4)
        elif act == "save":
            self.do_bookmark()
            self.rest(0.25, 0.8)
        elif act == "link":
            self.copy_link()
            self.rest(0.6, 1.4)
        elif act == "browse":
            self.browse_comments()
            self.rest(0.8, 1.8)
        elif act == "comment":
            if self._remaining() <= 25.0:
                return
            self.post_comment(self.bank.pick())
            commented.add(frame_idx)
            self._last_comment_t = time.monotonic()
            self.rest(1.0, 2.5)

    def _recover_feed(self) -> dict:
        """Return screen info for a regular feed card, recovering from nested pages."""
        d = self.dev
        info = d.screen_info()
        backs = 0
        while info.get("ok") and not info["on_main"] and backs < 5:
            self.log("не лента — закрываю экран кнопкой «назад»", "warn")
            d.key(4)
            self.rest(0.9, 1.5)
            info = d.screen_info()
            backs += 1
        if info.get("ok") and not info["on_main"]:
            self.log("всё ещё не лента — перезапускаю TikTok", "warn")
            d.sh(f"am force-stop {d.tk_pkg}")
            self.rest(0.8, 1.4)
            d.sh(f"monkey -p {d.tk_pkg} -c android.intent.category.LAUNCHER 1")
            self.rest(5.0, 7.0)
            info = d.screen_info()
        return info

    def run(self) -> None:
        a, r, d = self.s, self.rng, self.dev
        d.wake_if_asleep()
        d.ensure_tiktok()
        d.ensure_adb_keyboard()
        self._start_mono = time.monotonic()
        deadline = self._start_mono + a.minutes * 60.0
        self._deadline = deadline
        self._last_comment_t = -1e9
        self._no_like_streak = 0
        self._mood = 1.0
        self._seen_links = set()

        frame_idx = 0
        liked_frames: set[int] = set()
        commented_frames: set[int] = set()
        actions_since_break = 0
        next_break_at = r.randint(a.break_every_min, a.break_every_max)
        promo_skips = 0

        def remaining() -> float:
            return deadline - time.monotonic()

        self.log(
            f"старт сессии: {a.minutes:.0f} мин · лайки={a.like_rate:.2f} · "
            f"комменты={a.comment_rate:.2f} (макс {a.comment_max}) · "
            f"ссылки={a.link_rate:.2f} · чтение={a.browse_rate:.2f}",
            "info",
        )
        self.emit_stats()

        try:
            while remaining() > 1.0:
                if a.max_videos and self.stats["videos"] >= a.max_videos:
                    break
                d.wake_if_asleep()
                if d.foreground_pkg() not in TIKTOK_PKGS:
                    d.ensure_tiktok()

                # make sure we're on a normal feed card before touching anything
                info = self._recover_feed()
                if info.get("ok") and not info["ready"]:
                    if info["on_main"] and promo_skips < 4:
                        self.log(
                            "промо/сериал-карточка без кнопок — листаю дальше", "dim"
                        )
                        promo_skips += 1
                        self.wait(min(r.uniform(1.2, 3.2), max(0.5, remaining())))
                        self.swipe_next()
                        frame_idx += 1
                        continue
                    if info["on_main"]:
                        self.log(
                            "слишком много промо подряд — перезапускаю ленту", "warn"
                        )
                        d.sh(f"am force-stop {d.tk_pkg}")
                        self.rest(0.8, 1.4)
                        d.sh(
                            f"monkey -p {d.tk_pkg} -c android.intent.category.LAUNCHER 1"
                        )
                        self.rest(5.0, 7.0)
                        promo_skips = 0
                        continue
                    self.log("лента не распознана — короткая пауза", "warn")
                    self.wait(1.2)
                    continue
                promo_skips = 0

                # mood drifts slowly: engagement isn't uniform across a session
                self._mood = clamp(self._mood + r.gauss(0, 0.07), 0.72, 1.28)

                # --- plan a random combo for this video -------------------
                acts = self._choose_actions(frame_idx, liked_frames, commented_frames)
                if "like" in acts:
                    self._no_like_streak = 0
                else:
                    self._no_like_streak += 1

                # --- watch (an early light action may happen mid-watch) ---
                watch = min(self.watch_seconds(), max(1.0, remaining()))
                paused = 0.0
                if (
                    a.pause_enabled
                    and r.random() < a.pause_rate
                    and remaining() > watch + 6
                ):
                    paused = self.maybe_pause_video()
                active_watch = max(1.0, watch - paused)
                self.log(
                    f"видео #{self.stats['videos'] + 1} · смотрю {watch:.1f}с"
                    + (" (с паузой)" if paused else "")
                    + (f" · план: {', '.join(acts)}" if acts else " · без действий"),
                    "watch",
                )
                t0 = time.monotonic()
                light = [x for x in acts if x in ("like", "save")]
                if light and active_watch > 5.0 and r.random() < 0.45:
                    early = r.choice(light)
                    acts.remove(early)
                    first = active_watch * r.uniform(0.30, 0.68)
                    self.wait(first)
                    self._execute(early, frame_idx, liked_frames, commented_frames)
                    self.wait(max(0.2, active_watch - first))
                else:
                    self.wait(active_watch)
                self.stats["watched_s"] += time.monotonic() - t0
                self.stats["videos"] += 1
                self.emit_stats()

                # --- remaining actions in random order --------------------
                r.shuffle(acts)
                for act in acts:
                    self._execute(act, frame_idx, liked_frames, commented_frames)

                # --- scroll ------------------------------------------------
                if a.back_enabled and frame_idx > 0 and r.random() < a.back_rate:
                    self.swipe_prev()
                    frame_idx -= 1
                    self.stats["backs"] += 1
                    self.log("скролл назад, к прошлому видео", "scroll")
                    self.wait(min(r.uniform(2.0, 6.0), max(1.0, remaining())))
                else:
                    self.swipe_next()
                    frame_idx += 1

                actions_since_break += 1

                # --- micro pause ------------------------------------------
                if r.random() < a.micro_pause_rate and remaining() > 15:
                    self.rest(5.0, 14.0)

                # --- longer break -----------------------------------------
                if (
                    a.breaks_enabled
                    and actions_since_break >= next_break_at
                    and remaining() > 45
                ):
                    brk = min(
                        r.uniform(a.break_min, a.break_max), max(5.0, remaining() - 2.0)
                    )
                    self.log(f"перерыв {brk:.0f}с (телефон лежит)", "pause")
                    self.wait(brk)
                    self.stats["breaks"] += 1
                    actions_since_break = 0
                    next_break_at = r.randint(a.break_every_min, a.break_every_max)
                    d.wake_if_asleep()
                    d.ensure_tiktok()
        except Stopped:
            self.log("остановлено пользователем", "warn")
        finally:
            try:
                d.ime_set(IME_GBOARD)
            except Exception:
                pass
            self.emit_stats()
            st = self.stats
            self.log(
                f"итог: видео={st['videos']} лайков={st['likes']} комментов={st['comments']} "
                f"ссылок={st['links']} сохранений={st['bookmarks']} "
                f"лайков комментов={st['comment_likes']} за {st['elapsed_s'] / 60:.1f} мин",
                "info",
            )


# ---------------------------------------------------------------------------
# Headless CLI
# ---------------------------------------------------------------------------


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Human-paced TikTok warming over ADB")
    p.add_argument("--serial", default=None)
    p.add_argument("--minutes", type=float, default=25.0)
    p.add_argument("--max-videos", type=int, default=0)
    p.add_argument("--like-rate", type=float, default=0.60)
    p.add_argument("--bookmark-rate", type=float, default=0.035)
    p.add_argument("--comment-rate", type=float, default=0.35)
    p.add_argument("--comment-max", type=int, default=7)
    p.add_argument("--comment-min-gap", type=float, default=150.0)
    p.add_argument("--no-comments", action="store_true")
    p.add_argument("--browse-rate", type=float, default=0.10)
    p.add_argument("--link-rate", type=float, default=0.08)
    p.add_argument("--no-links", action="store_true")
    p.add_argument("--no-likes", action="store_true")
    p.add_argument("--pause-rate", type=float, default=0.05)
    p.add_argument("--back-rate", type=float, default=0.04)
    p.add_argument("--seed", type=int, default=None)
    return p.parse_args()


def main() -> None:
    args = parse_args()
    settings = Settings(
        minutes=args.minutes,
        max_videos=args.max_videos,
        seed=args.seed,
        like_enabled=not args.no_likes,
        like_rate=args.like_rate,
        bookmark_rate=args.bookmark_rate,
        comment_enabled=not args.no_comments,
        comment_rate=args.comment_rate,
        comment_max=args.comment_max,
        comment_min_gap=args.comment_min_gap,
        browse_rate=args.browse_rate,
        links_enabled=not args.no_links,
        link_rate=args.link_rate,
        pause_rate=args.pause_rate,
        back_rate=args.back_rate,
    )
    dev = Device(args.serial)
    Engine(dev, settings).run()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nstopped", file=sys.stderr)

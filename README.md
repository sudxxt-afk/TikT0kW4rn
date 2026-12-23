# TikTok Warmer

Human-paced TikTok account warming over ADB with a Textual TUI control deck.

## Features

- Randomized watch time, pauses, breaks, swipes, taps (jittered coords and durations)
- Verified likes (heart color check, skips already-liked, double-tap or heart tap)
- Verified bookmarks (yellow-icon guard against un-saving)
- Russian comment posting via ADBKeyboard (`comments.txt`, 278 entries, anti-repeat)
- Comment browsing + randomized comment likes
- Link copying via Share → "Ссылка" only (never to contacts/apps), saved to `links.txt`
- Dynamic right-column icon detection from screenshots (no fixed screen fractions)
- Feed recovery: skips promo/series cards, backs out of nested pages, relaunches TikTok
- Random action combos: none / one / two+ per video

## Requirements

- Linux with `adb` in PATH
- Python 3.10+ with `textual` and `pillow` (`pip install textual pillow`)
- Android device with USB debugging authorized
- `ADBKeyboard.apk` installed once: `adb install ADBKeyboard.apk`

## Run

```bash
ttwarm                  # installed launcher (symlink to ./ttwarm)
# or
python3 app.py          # GUI
python3 warm.py --minutes 25   # headless
```

Install launcher:

```bash
sudo ln -sf "$PWD/ttwarm" /usr/local/bin/ttwarm
```

## Files

- `warm.py` — ADB engine (Device + Engine)
- `app.py` — Textual TUI
- `comments.txt` — Russian comment dictionary, one per line
- `links.txt` — copied links log (created at runtime)
- `ADBKeyboard.apk` — unicode input IME

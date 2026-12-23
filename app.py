#!/usr/bin/env python3
"""TikTok Warmer — control deck (Textual TUI over the ADB warming engine)."""

from __future__ import annotations

import queue
import threading
import time

from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Button, Checkbox, Input, Label, RichLog, Static

from warm import Device, Engine, SCRIPT_DIR, Settings

BANNER = r""" _____ ___ _  _______ ___  _  __ __      ___   ___ __  __ ___ ___
|_   _|_ _| |/ /_   _/ _ \| |/ / \ \    / /_\ | _ \  \/  | __| _ \
  | |  | || ' <  | || (_) | ' <   \ \/\/ / _ \|   / |\/| | _||   /
  |_| |___|_|\_\ |_| \___/|_|\_\   \_/\_/_/ \_\_|_\_|  |_|___|_|_\
"""

SUBTITLE = (
    "── human-paced adb engine ──  лайки · комменты · ссылки · чтение · паузы  ──"
)

KIND_STYLES = {
    "info": "#e6e6f2",
    "watch": "#b9b9cf",
    "like": "bold #fe2c55",
    "comment": "#25f4ee",
    "link": "#4ade80",
    "save": "#facc15",
    "pause": "#94a3b8",
    "scroll": "#a78bfa",
    "warn": "bold #f59e0b",
    "error": "bold #ef4444",
    "dim": "#5c5c74",
}


class TikTokWarmerApp(App):
    TITLE = "TikTok Warmer"
    CSS = """
    Screen {
        background: #07070d;
        color: #e6e6f0;
    }
    #banner {
        width: 100%;
        text-align: center;
        color: #25f4ee;
        text-style: bold;
        padding: 0;
    }
    #subtitle {
        width: 100%;
        text-align: center;
        color: #fe2c55;
        text-style: bold;
        padding-bottom: 0;
    }
    #status {
        width: 100%;
        text-align: center;
        color: #8b8ba3;
        padding-bottom: 1;
    }
    #main {
        height: 1fr;
    }
    #left {
        width: 43;
        height: 1fr;
        border: round #2a2a3d;
        padding: 0 1;
        margin-right: 1;
    }
    #right {
        width: 1fr;
        height: 1fr;
        border: round #2a2a3d;
        padding: 0 1;
    }
    .card-title {
        color: #fe2c55;
        text-style: bold;
        margin-top: 0;
        margin-bottom: 0;
    }
    .sub-title {
        color: #6b6b85;
        margin-bottom: 0;
    }
    .row {
        height: 1;
        align: center middle;
    }
    .row Checkbox {
        width: 1fr;
        height: 1;
        border: none;
        padding: 0;
        background: transparent;
    }
    .row Label {
        width: auto;
        color: #8b8ba3;
        padding-left: 1;
        padding-right: 1;
    }
    Input {
        height: 1;
        border: none;
        padding: 0 1;
        background: #12121e;
        color: #25f4ee;
        width: 7;
    }
    Input:focus {
        background: #1c1c30;
        color: #ffffff;
    }
    #minutes { width: 8; }
    #seed { width: 10; }
    #btns {
        height: 3;
        margin-top: 1;
    }
    #btns Button {
        width: 1fr;
        height: 3;
        border: none;
        text-style: bold;
        margin-right: 1;
    }
    #btn-start {
        background: #1db954;
        color: #04140a;
    }
    #btn-start:hover {
        background: #2be06b;
    }
    #btn-stop {
        background: #7a1226;
        color: #ffd7dd;
    }
    #btn-stop:hover {
        background: #b3142f;
    }
    #btn-clear {
        background: #1a1a2a;
        color: #8b8ba3;
        margin-right: 0;
    }
    #btn-clear:hover {
        background: #26263c;
    }
    #stats {
        height: auto;
        background: #10101b;
        color: #e6e6f0;
        padding: 0 1;
        margin-bottom: 1;
    }
    #log {
        height: 1fr;
        border: none;
        background: transparent;
        padding: 0;
        scrollbar-size-vertical: 1;
    }
    #foot {
        width: 100%;
        text-align: center;
        color: #4b4b63;
        padding-top: 0;
    }
    """

    def __init__(self) -> None:
        super().__init__()
        self.device: Device | None = None
        self.engine: Engine | None = None
        self.stop_event: threading.Event | None = None
        self.running = False
        self.q: queue.Queue = queue.Queue()
        self.last_stats: dict = {}

    # -- layout ---------------------------------------------------------
    def compose(self) -> ComposeResult:
        yield Static(BANNER, id="banner")
        yield Static(SUBTITLE, id="subtitle")
        yield Static("ищу устройство...", id="status")
        with Horizontal(id="main"):
            with VerticalScroll(id="left"):
                yield Static("СЕССИЯ", classes="card-title")
                with Horizontal(classes="row"):
                    yield Label("минут", classes="lbl")
                    yield Input(value="25", id="minutes")
                    yield Label("seed", classes="lbl")
                    yield Input(placeholder="random", id="seed")
                yield Static("ДЕЙСТВИЯ  вкл / вероятность", classes="card-title")
                with Horizontal(classes="row"):
                    yield Checkbox("Лайки", id="cb_like", value=True, compact=True)
                    yield Input(value="0.60", id="like_rate")
                with Horizontal(classes="row"):
                    yield Checkbox(
                        "Комментарии", id="cb_comment", value=True, compact=True
                    )
                    yield Input(value="0.35", id="comment_rate")
                with Horizontal(classes="row"):
                    yield Label("лимит", classes="lbl")
                    yield Input(value="7", id="comment_max")
                    yield Label("интервал, с", classes="lbl")
                    yield Input(value="150", id="comment_gap")
                with Horizontal(classes="row"):
                    yield Checkbox(
                        "Читать комменты", id="cb_browse", value=True, compact=True
                    )
                    yield Input(value="0.10", id="browse_rate")
                with Horizontal(classes="row"):
                    yield Checkbox(
                        "Лайкать комменты", id="cb_clike", value=True, compact=True
                    )
                    yield Input(value="0.35", id="comment_like_rate")
                with Horizontal(classes="row"):
                    yield Checkbox(
                        "Копировать ссылки", id="cb_links", value=True, compact=True
                    )
                    yield Input(value="0.08", id="link_rate")
                with Horizontal(classes="row"):
                    yield Checkbox("Сохранения", id="cb_save", value=True, compact=True)
                    yield Input(value="0.035", id="bookmark_rate")
                with Horizontal(classes="row"):
                    yield Checkbox(
                        "Пауза видео", id="cb_pause", value=True, compact=True
                    )
                    yield Input(value="0.05", id="pause_rate")
                with Horizontal(classes="row"):
                    yield Checkbox(
                        "Скролл назад", id="cb_back", value=True, compact=True
                    )
                    yield Input(value="0.04", id="back_rate")
                with Horizontal(classes="row"):
                    yield Checkbox("Перерывы", id="cb_breaks", value=True, compact=True)
                    yield Label("35–140с каждые 18–40 действий", classes="sub-title")
                yield Static("ИНТЕРФЕЙС", classes="card-title")
                with Horizontal(classes="row"):
                    yield Checkbox(
                        "Плавные human-тапы", id="cb_human", value=True, compact=True
                    )
                    yield Label("всегда вкл", classes="sub-title")
                with Horizontal(id="btns"):
                    yield Button("СТАРТ", id="btn-start")
                    yield Button("СТОП", id="btn-stop", disabled=True)
                    yield Button("ЛОГ", id="btn-clear")
            with Vertical(id="right"):
                yield Static("", id="stats")
                yield RichLog(
                    id="log", highlight=False, markup=False, wrap=True, auto_scroll=True
                )
        yield Static(
            "ADB · sendevent-класс эмуляции касаний · рандомные комбо действий · ссылки → links.txt",
            id="foot",
        )

    # -- lifecycle ------------------------------------------------------
    def on_mount(self) -> None:
        self.set_interval(0.12, self._drain)
        self._render_stats({})
        self._refresh_device()
        self.query_one("#log", RichLog).write(
            Text.assemble(
                (time.strftime("%H:%M:%S "), "dim #5c5c74"),
                ("добро пожаловать. выбери действия слева и жми СТАРТ", "#8b8ba3"),
            )
        )

    def _refresh_device(self) -> None:
        status = self.query_one("#status", Static)
        try:
            self.device = Device()
            self._log(
                f"устройство на связи: {self.device.serial} · "
                f"{self.device.w}×{self.device.h} · {self.device.tk_pkg}",
                "link",
            )
            status.update(
                Text.assemble(
                    ("● ", "bold #4ade80"),
                    (
                        f"{self.device.serial}  ·  {self.device.w}×{self.device.h}  ·  {self.device.tk_pkg}",
                        "#8b8ba3",
                    ),
                )
            )
        except Exception as e:
            self.device = None
            status.update(Text(f"✕ {e}", style="bold #ef4444"))
            self._log(f"устройство не найдено: {e}", "error")

    def on_unmount(self) -> None:
        if self.stop_event is not None:
            self.stop_event.set()

    # -- helpers --------------------------------------------------------
    def _log(self, msg: str, kind: str = "info") -> None:
        t = Text()
        t.append(time.strftime("%H:%M:%S") + " ", style="dim #5c5c74")
        t.append(msg, style=KIND_STYLES.get(kind, "#e6e6f2"))
        self.query_one("#log", RichLog).write(t)

    def _val(self, wid: str, default: float, lo: float, hi: float) -> float:
        try:
            v = float(self.query_one(f"#{wid}", Input).value.replace(",", ".").strip())
        except Exception:
            v = default
        return max(lo, min(hi, v))

    def _chk(self, wid: str) -> bool:
        return self.query_one(f"#{wid}", Checkbox).value

    def _build_settings(self) -> Settings:
        seed_txt = self.query_one("#seed", Input).value.strip()
        seed = int(seed_txt) if seed_txt.lstrip("-").isdigit() else None
        return Settings(
            minutes=self._val("minutes", 25.0, 0.2, 600.0),
            seed=seed,
            like_enabled=self._chk("cb_like"),
            like_rate=self._val("like_rate", 0.60, 0.0, 0.97),
            bookmark_enabled=self._chk("cb_save"),
            bookmark_rate=self._val("bookmark_rate", 0.035, 0.0, 0.97),
            comment_enabled=self._chk("cb_comment"),
            comment_rate=self._val("comment_rate", 0.35, 0.0, 0.95),
            comment_max=int(self._val("comment_max", 7, 0, 100)),
            comment_min_gap=self._val("comment_gap", 150.0, 5.0, 7200.0),
            browse_enabled=self._chk("cb_browse"),
            browse_rate=self._val("browse_rate", 0.10, 0.0, 0.95),
            comment_like_rate=(
                self._val("comment_like_rate", 0.35, 0.0, 1.0)
                if self._chk("cb_clike")
                else 0.0
            ),
            links_enabled=self._chk("cb_links"),
            link_rate=self._val("link_rate", 0.08, 0.0, 0.97),
            pause_enabled=self._chk("cb_pause"),
            pause_rate=self._val("pause_rate", 0.05, 0.0, 1.0),
            back_enabled=self._chk("cb_back"),
            back_rate=self._val("back_rate", 0.04, 0.0, 1.0),
            breaks_enabled=self._chk("cb_breaks"),
            links_file=str(SCRIPT_DIR / "links.txt"),
            comments_file=str(SCRIPT_DIR / "comments.txt"),
        )

    def _render_stats(self, st: dict) -> None:
        def item(label: str, key: str, color: str) -> Text:
            return Text.assemble(
                (f"{label} ", "#6b6b85"),
                (str(st.get(key, 0)), f"bold {color}"),
            )

        elapsed = st.get("elapsed_s", 0)
        head = Text.assemble(
            ("СЕССИЯ  ", "bold #fe2c55"),
            (
                "● RUN" if self.running else "○ IDLE",
                "bold #4ade80" if self.running else "#6b6b85",
            ),
            ("   ВРЕМЯ  ", "#6b6b85"),
            (f"{int(elapsed // 60):02d}:{int(elapsed % 60):02d}", "bold #e6e6f2"),
            ("   СМОТРЕЛ  ", "#6b6b85"),
            (f"{int(st.get('watched_s', 0))}с", "bold #e6e6f2"),
        )
        l2 = Text.assemble(
            item("ВИДЕО", "videos", "#5eead4"),
            ("   ", ""),
            item("♥ ЛАЙКИ", "likes", "#fe2c55"),
            ("   ", ""),
            item("✎ КОММЕНТЫ", "comments", "#25f4ee"),
            ("   ", ""),
            item("⛓ ССЫЛКИ", "links", "#4ade80"),
        )
        l3 = Text.assemble(
            item("★ СОХР", "bookmarks", "#facc15"),
            ("   ", ""),
            item("♡ ЛАЙКИ КОММ", "comment_likes", "#f472b6"),
            ("   ", ""),
            item("☰ ЧТЕНИЕ", "browses", "#a78bfa"),
            ("   ", ""),
            item("⏸ ПАУЗЫ", "pauses", "#94a3b8"),
            ("   ", ""),
            item("↩ НАЗАД", "backs", "#94a3b8"),
            ("   ", ""),
            item("☕ ПЕРЕРЫВЫ", "breaks", "#f59e0b"),
        )
        self.query_one("#stats", Static).update(Text("\n").join([head, l2, l3]))

    # -- queue pump -----------------------------------------------------
    def _drain(self) -> None:
        try:
            while True:
                item = self.q.get_nowait()
                kind = item[0]
                if kind == "log":
                    self._log(item[1], item[2])
                elif kind == "stats":
                    self.last_stats = item[1]
                    self._render_stats(item[1])
                elif kind == "done":
                    self._on_done()
        except queue.Empty:
            pass

    # -- buttons --------------------------------------------------------
    @on(Button.Pressed, "#btn-clear")
    def _clear_log(self) -> None:
        self.query_one("#log", RichLog).clear()

    @on(Button.Pressed, "#btn-start")
    def _start(self) -> None:
        if self.running:
            return
        if self.device is None:
            self._refresh_device()
            if self.device is None:
                return
        settings = self._build_settings()
        self.stop_event = threading.Event()
        self.running = True
        self.last_stats = {}
        self.engine = None
        self._render_stats({})
        self.query_one("#btn-start", Button).disabled = True
        self.query_one("#btn-stop", Button).disabled = False
        self._log(
            f"запуск: {settings.minutes:.1f} мин · прослушка действий включена", "info"
        )
        self._worker(settings)

    @on(Button.Pressed, "#btn-stop")
    def _stop(self) -> None:
        if not self.running or self.stop_event is None:
            return
        self.stop_event.set()
        self.query_one("#btn-stop", Button).disabled = True
        self._log("останавливаю сессию...", "warn")

    def _on_done(self) -> None:
        self.running = False
        self.query_one("#btn-start", Button).disabled = False
        self.query_one("#btn-stop", Button).disabled = True
        self._log("── сессия завершена ──", "info")

    # -- engine worker --------------------------------------------------
    @work(thread=True, exclusive=True)
    def _worker(self, settings: Settings) -> None:
        def log_cb(msg: str, kind: str) -> None:
            self.q.put(("log", msg, kind))

        def stats_cb(st: dict) -> None:
            self.q.put(("stats", st))

        try:
            engine = Engine(
                self.device,
                settings,
                log_cb=log_cb,
                stats_cb=stats_cb,
                stop_event=self.stop_event,
            )
            self.engine = engine
            engine.run()
        except Exception as e:
            self.q.put(("log", f"ошибка движка: {type(e).__name__}: {e}", "error"))
        finally:
            self.q.put(("done",))


if __name__ == "__main__":
    TikTokWarmerApp().run()

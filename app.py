from __future__ import annotations

import ctypes
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

if os.name == "nt":
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass

import mss
from PIL import Image
from pynput import keyboard, mouse
from pynput.keyboard import Key, KeyCode
from pynput.mouse import Button

APP_NAME = "螢幕操作錄製器"
FPS = 10
MOVE_SAMPLE_SECONDS = 0.03


def key_payload(value: Key | KeyCode) -> dict[str, Any]:
    if isinstance(value, Key):
        return {"kind": "special", "name": value.name, "char": None, "vk": None}
    return {"kind": "key", "name": None, "char": value.char, "vk": value.vk}


def key_from_payload(payload: dict[str, Any]) -> Key | KeyCode:
    if payload.get("kind") == "special":
        return getattr(Key, str(payload["name"]))
    vk = payload.get("vk")
    if vk is not None:
        return KeyCode.from_vk(int(vk))
    char = payload.get("char")
    if char:
        return KeyCode.from_char(str(char))
    raise ValueError("無法辨識這個按鍵")


def key_label(payload: dict[str, Any]) -> str:
    if payload.get("kind") == "special":
        return str(payload.get("name", "key")).replace("_", " ").upper()
    char = payload.get("char")
    return repr(char) if char else f"VK {payload.get('vk')}"


class Recorder:
    def __init__(self, messages: queue.Queue[tuple[str, Any]]) -> None:
        self.messages = messages
        self.events: list[dict[str, Any]] = []
        self.is_recording = False
        self.is_playing = False
        self.monitor_index = 1
        self.repeat_count = 1
        self.repeat_delay = 1.0
        self.speed = 1.0
        self.macro_path: str | None = None
        self.video_path: str | None = None
        self.started_at = 0.0
        self.screen: dict[str, int] = {}
        self.monitor_list: list[dict[str, int]] = []
        self._last_move_at = 0.0
        self._last_move: tuple[int, int] | None = None
        self._stop_playback = threading.Event()
        self._video_stop = threading.Event()
        self._video_thread: threading.Thread | None = None
        self._playback_thread: threading.Thread | None = None
        self._keyboard_listener: keyboard.Listener | None = None
        self._mouse_listener: mouse.Listener | None = None
        self._frames_dir: Path | None = None
        self._video_error: str | None = None
        self._lock = threading.RLock()
        self.hotkeys: queue.SimpleQueue[str] = queue.SimpleQueue()
        self._read_monitors()
        self._start_listeners()

    def _read_monitors(self) -> None:
        with mss.MSS() as capture:
            self.monitor_list = [
                {name: int(monitor[name]) for name in ("left", "top", "width", "height")}
                for monitor in capture.monitors[1:]
            ]

    def _start_listeners(self) -> None:
        self._mouse_listener = mouse.Listener(
            on_move=self._on_move, on_click=self._on_click, on_scroll=self._on_scroll
        )

        def on_press(key: Key | KeyCode) -> None:
            if key == Key.f8:
                self.hotkeys.put("record")
            elif key == Key.f9:
                self.hotkeys.put("play")
            elif key == Key.f10:
                self.hotkeys.put("stop")
            else:
                self._on_key_press(key)

        def on_release(key: Key | KeyCode) -> None:
            if key not in (Key.f8, Key.f9, Key.f10):
                self._on_key_release(key)

        self._keyboard_listener = keyboard.Listener(on_press=on_press, on_release=on_release)
        self._mouse_listener.start()
        self._keyboard_listener.start()

    def _append(self, event: dict[str, Any]) -> None:
        if not self.is_recording:
            return
        event["t"] = round(time.perf_counter() - self.started_at, 4)
        with self._lock:
            self.events.append(event)

    def _on_move(self, x: int, y: int) -> None:
        if not self.is_recording or self.is_playing:
            return
        now = time.perf_counter()
        if now - self._last_move_at < MOVE_SAMPLE_SECONDS:
            return
        point = (int(x), int(y))
        self._last_move_at, self._last_move = now, point
        self._append({"type": "mouse_move", "x": point[0], "y": point[1]})

    def _on_click(self, x: int, y: int, button: Button, pressed: bool) -> None:
        if self.is_playing:
            return
        self._append({
            "type": "mouse_button", "x": int(x), "y": int(y),
            "button": button.name, "pressed": bool(pressed),
        })

    def _on_scroll(self, x: int, y: int, dx: int, dy: int) -> None:
        if self.is_playing:
            return
        self._append({
            "type": "mouse_scroll", "x": int(x), "y": int(y),
            "dx": int(dx), "dy": int(dy),
        })

    def _on_key_press(self, key: Key | KeyCode) -> None:
        if self.is_playing:
            return
        self._append({"type": "key", "action": "press", "key": key_payload(key)})

    def _on_key_release(self, key: Key | KeyCode) -> None:
        if self.is_playing:
            return
        self._append({"type": "key", "action": "release", "key": key_payload(key)})

    def begin_recording(self, record_video: bool, monitor_index: int) -> None:
        if self.is_recording or self.is_playing:
            return
        self._read_monitors()
        if not self.monitor_list:
            self.messages.put(("error", "找不到可錄製的螢幕。"))
            return
        self.monitor_index = min(max(1, monitor_index), len(self.monitor_list))
        self.screen = self.monitor_list[self.monitor_index - 1]
        self.events = []
        self._last_move_at = 0.0
        self._last_move = None
        self.started_at = time.perf_counter()
        self.is_recording = True
        if record_video:
            self._start_video()
        self.messages.put(("recording_started", None))
        self.messages.put(("status", "錄製中 · F8 停止"))

    def end_recording(self) -> None:
        if not self.is_recording:
            return
        self.is_recording = False
        self._stop_video()
        self.messages.put(("changed", None))
        self.messages.put(("recording_stopped", None))
        suffix = f"；影片輸出失敗：{self._video_error}" if self._video_error else ""
        self.messages.put(("status", f"錄製完成，共 {len(self.events)} 個操作{suffix}"))

    def _start_video(self) -> None:
        self._video_stop.clear()
        self._video_error = None
        self.video_path = None
        self._frames_dir = Path(tempfile.mkdtemp(prefix="screen_macro_"))
        self._video_thread = threading.Thread(target=self._capture_video, daemon=True)
        self._video_thread.start()

    def _capture_video(self) -> None:
        frames_dir = self._frames_dir
        try:
            monitor = self.screen
            area = {
                "left": monitor["left"], "top": monitor["top"],
                "width": monitor["width"], "height": monitor["height"],
            }
            with mss.MSS() as capture:
                frame_index = 0
                next_frame = time.perf_counter()
                interval = 1 / FPS
                while not self._video_stop.is_set():
                    frame = capture.grab(area)
                    image = Image.frombytes("RGB", frame.size, frame.rgb)
                    image.save(frames_dir / f"frame_{frame_index:06d}.jpg", "JPEG", quality=82)
                    frame_index += 1
                    next_frame += interval
                    self._video_stop.wait(max(0, next_frame - time.perf_counter()))
            if frame_index:
                ffmpeg = shutil.which("ffmpeg")
                if not ffmpeg:
                    raise RuntimeError("找不到 ffmpeg；已保留操作記錄，但無法輸出影片。")
                fd, output_name = tempfile.mkstemp(prefix="screen_macro_", suffix=".mp4")
                os.close(fd)
                target = Path(output_name)
                target.unlink(missing_ok=True)
                command = [
                    ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                    "-framerate", str(FPS), "-i", str(frames_dir / "frame_%06d.jpg"),
                    "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",
                    "-c:v", "mpeg4", "-q:v", "5", "-pix_fmt", "yuv420p",
                    "-movflags", "+faststart", str(target),
                ]
                result = subprocess.run(command, capture_output=True, text=True, timeout=180)
                if result.returncode != 0:
                    raise RuntimeError(result.stderr.strip() or "ffmpeg 影片編碼失敗")
                self.video_path = str(target)
        except Exception as exc:
            self._video_error = str(exc)
        finally:
            if frames_dir:
                for image_path in frames_dir.glob("frame_*.jpg"):
                    try:
                        image_path.unlink()
                    except OSError:
                        pass
            if self._video_error:
                self.messages.put(("status", f"螢幕影片未完成：{self._video_error}"))

    def _stop_video(self) -> None:
        self._video_stop.set()
        thread = self._video_thread
        if thread and thread.is_alive():
            thread.join(timeout=190)
        self._video_thread = None
        if self._frames_dir:
            for path in self._frames_dir.glob("*"):
                try:
                    path.unlink()
                except OSError:
                    pass
            try:
                self._frames_dir.rmdir()
            except OSError:
                pass
            self._frames_dir = None

    def save(self, path: str) -> None:
        target = Path(path).with_suffix(".json")
        video_target = target.with_suffix(".mp4")
        document = {
            "format": "screen-macro", "version": 1,
            "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "duration_seconds": round(self.events[-1]["t"], 3) if self.events else 0,
            "screen": self.screen, "monitor_index": self.monitor_index,
            "video": video_target.name if self.video_path else None,
            "events": self.events,
        }
        target.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
        if self.video_path and Path(self.video_path).exists():
            os.replace(self.video_path, video_target)
            self.video_path = str(video_target)
        self.macro_path = str(target)
        self.messages.put(("status", f"已儲存：{target.name}"))

    def load(self, path: str) -> None:
        document = json.loads(Path(path).read_text(encoding="utf-8"))
        if document.get("format") != "screen-macro" or not isinstance(document.get("events"), list):
            raise ValueError("這不是有效的操作錄製檔")
        events = document["events"]
        if any(not isinstance(item, dict) or "type" not in item or "t" not in item for item in events):
            raise ValueError("操作清單格式不完整")
        self.events = events
        self.screen = document.get("screen", {})
        self.monitor_index = int(document.get("monitor_index", 1))
        self.macro_path = path
        video_name = document.get("video")
        candidate = Path(path).parent / video_name if video_name else None
        self.video_path = str(candidate) if candidate and candidate.exists() else None
        self.messages.put(("changed", None))
        self.messages.put(("status", f"已載入：{Path(path).name}（{len(events)} 個操作）"))

    def play(self) -> None:
        if self.is_recording or self.is_playing:
            return
        if not self.events:
            self.messages.put(("error", "請先錄製或載入一份操作。"))
            return
        self._stop_playback.clear()
        self.is_playing = True
        self._playback_thread = threading.Thread(target=self._play_worker, daemon=True)
        self._playback_thread.start()
        self.messages.put(("playback_started", None))

    def stop_playback(self) -> None:
        self._stop_playback.set()

    def _play_worker(self) -> None:
        m = mouse.Controller()
        k = keyboard.Controller()
        held_keys: set[Key | KeyCode] = set()
        held_buttons: set[Button] = set()
        try:
            for cycle in range(max(1, self.repeat_count)):
                if cycle and self._stop_playback.wait(max(0, self.repeat_delay)):
                    break
                previous = 0.0
                for event in self.events:
                    if self._stop_playback.is_set():
                        break
                    current = float(event.get("t", previous))
                    delay = max(0.0, (current - previous) / max(0.1, self.speed))
                    if self._stop_playback.wait(delay):
                        break
                    self._execute_event(event, m, k, held_keys, held_buttons)
                    previous = current
                if self._stop_playback.is_set():
                    break
            self.messages.put(("status", "回放已停止" if self._stop_playback.is_set() else "回放完成"))
        except Exception as exc:
            self.messages.put(("status", f"回放發生錯誤：{exc}"))
        finally:
            for key in held_keys:
                try:
                    k.release(key)
                except Exception:
                    pass
            for button in held_buttons:
                try:
                    m.release(button)
                except Exception:
                    pass
            self.is_playing = False
            self.messages.put(("playback_stopped", None))

    def _execute_event(
        self, event: dict[str, Any], m: mouse.Controller, k: keyboard.Controller,
        held_keys: set[Key | KeyCode], held_buttons: set[Button],
    ) -> None:
        kind = event["type"]
        if kind == "mouse_move":
            m.position = (int(event["x"]), int(event["y"]))
        elif kind == "mouse_button":
            m.position = (int(event["x"]), int(event["y"]))
            button = getattr(Button, event["button"])
            if event["pressed"]:
                m.press(button)
                held_buttons.add(button)
            else:
                m.release(button)
                held_buttons.discard(button)
        elif kind == "mouse_scroll":
            m.position = (int(event["x"]), int(event["y"]))
            m.scroll(int(event.get("dx", 0)), int(event.get("dy", 0)))
        elif kind == "key":
            key = key_from_payload(event["key"])
            if event["action"] == "press":
                k.press(key)
                held_keys.add(key)
            else:
                k.release(key)
                held_keys.discard(key)


class MacroApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title(APP_NAME)
        self.root.geometry("900x660")
        self.root.minsize(760, 520)
        self.messages: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.recorder = Recorder(self.messages)
        self._countdown = 0
        self._setup_ui()
        self._poll_messages()
        self.root.protocol("WM_DELETE_WINDOW", self.close)

    def _setup_ui(self) -> None:
        main = ttk.Frame(self.root, padding=12)
        main.pack(fill="both", expand=True)
        ttk.Label(
            main,
            text="錄下螢幕操作，需要時再按一次回放。錄製期間輸入的按鍵與文字也會保存。",
            wraplength=850,
        ).pack(anchor="w", pady=(0, 10))

        actions = ttk.Frame(main)
        actions.pack(fill="x", pady=(0, 10))
        self.record_button = ttk.Button(actions, text="● 開始錄製 (F8)", command=self._record_clicked)
        self.record_button.pack(side="left", fill="x", expand=True, padx=(0, 6), ipady=7)
        self.play_button = ttk.Button(actions, text="▶ 回放 (F9)", command=self._play_clicked)
        self.play_button.pack(side="left", fill="x", expand=True, padx=6, ipady=7)
        self.stop_button = ttk.Button(actions, text="■ 緊急停止 (F10)", command=self.recorder.stop_playback)
        self.stop_button.pack(side="left", fill="x", expand=True, padx=(6, 0), ipady=7)

        settings = ttk.LabelFrame(main, text="設定", padding=8)
        settings.pack(fill="x", pady=(0, 10))
        ttk.Label(settings, text="錄製螢幕").grid(row=0, column=0, sticky="w", padx=5, pady=4)
        monitors = [f"螢幕 {i} · {m['width']} × {m['height']}" for i, m in enumerate(self.recorder.monitor_list, 1)]
        self.monitor_combo = ttk.Combobox(settings, state="readonly", values=monitors, width=30)
        if monitors:
            self.monitor_combo.current(0)
        else:
            self.monitor_combo["values"] = ["找不到螢幕"]
            self.monitor_combo.current(0)
        self.monitor_combo.grid(row=0, column=1, sticky="w", padx=5, pady=4)
        self.video_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(settings, text=f"同步錄製螢幕影片（{FPS} FPS）", variable=self.video_var).grid(row=0, column=2, sticky="w", padx=10, pady=4)
        ttk.Label(settings, text="回放次數").grid(row=1, column=0, sticky="w", padx=5, pady=4)
        self.repeat_var = tk.IntVar(value=1)
        ttk.Spinbox(settings, from_=1, to=999, textvariable=self.repeat_var, width=8).grid(row=1, column=1, sticky="w", padx=5, pady=4)
        ttk.Label(settings, text="回放速度").grid(row=1, column=2, sticky="e", padx=5, pady=4)
        self.speed_var = tk.DoubleVar(value=1.0)
        ttk.Spinbox(settings, from_=0.1, to=10.0, increment=0.1, textvariable=self.speed_var, width=8).grid(row=1, column=3, sticky="w", padx=5, pady=4)
        ttk.Label(settings, text="每輪間隔（秒）").grid(row=1, column=4, sticky="e", padx=5, pady=4)
        self.delay_var = tk.DoubleVar(value=1.0)
        ttk.Spinbox(settings, from_=0.0, to=3600.0, increment=0.5, textvariable=self.delay_var, width=8).grid(row=1, column=5, sticky="w", padx=5, pady=4)

        file_row = ttk.Frame(main)
        file_row.pack(fill="x", pady=(0, 7))
        ttk.Button(file_row, text="儲存錄製…", command=self._save_clicked).pack(side="left", padx=(0, 5))
        ttk.Button(file_row, text="載入錄製…", command=self._load_clicked).pack(side="left", padx=5)
        ttk.Button(file_row, text="刪除選取操作", command=self._delete_selected).pack(side="left", padx=5)
        ttk.Label(file_row, text="所選操作延遲（秒）").pack(side="left", padx=(18, 4))
        self.event_delay_var = tk.DoubleVar(value=0.0)
        ttk.Spinbox(file_row, from_=0.0, to=3600.0, increment=0.1, textvariable=self.event_delay_var, width=9).pack(side="left", padx=3)
        ttk.Button(file_row, text="套用", command=self._apply_delay).pack(side="left", padx=3)

        columns = ("time", "type", "details", "position")
        self.table = ttk.Treeview(main, columns=columns, show="headings", selectmode="browse")
        for col, title, width in (
            ("time", "時間", 100), ("type", "操作", 145),
            ("details", "內容", 260), ("position", "位置", 140),
        ):
            self.table.heading(col, text=title)
            self.table.column(col, width=width, anchor="w")
        scroll = ttk.Scrollbar(main, orient="vertical", command=self.table.yview)
        self.table.configure(yscrollcommand=scroll.set)
        self.table.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.status = tk.StringVar(value="就緒 · F8 錄製 · F9 回放 · F10 停止")
        ttk.Label(self.root, textvariable=self.status, anchor="w", padding=(12, 6)).pack(fill="x")

    def _poll_messages(self) -> None:
        while True:
            try:
                name, value = self.messages.get_nowait()
            except queue.Empty:
                break
            if name == "status":
                self.status.set(value)
            elif name == "error":
                messagebox.showwarning(APP_NAME, value, parent=self.root)
            elif name == "changed":
                self.refresh_table()
            elif name == "recording_started":
                self.record_button.configure(text="● 停止錄製 (F8)")
                self.play_button.state(["disabled"])
            elif name == "recording_stopped":
                self.record_button.configure(text="● 開始錄製 (F8)")
                self.play_button.state(["!disabled"] if self.recorder.events else ["disabled"])
            elif name == "playback_started":
                self.record_button.state(["disabled"])
                self.play_button.state(["disabled"])
                self.stop_button.state(["!disabled"])
            elif name == "playback_stopped":
                self.record_button.state(["!disabled"])
                self.stop_button.state(["disabled"])
                self.play_button.state(["!disabled"] if self.recorder.events else ["disabled"])
        while True:
            try:
                hotkey = self.recorder.hotkeys.get_nowait()
            except queue.Empty:
                break
            if hotkey == "record":
                self._record_clicked()
            elif hotkey == "play":
                self._play_clicked()
            elif hotkey == "stop":
                self.recorder.stop_playback()
        self.root.after(50, self._poll_messages)

    def _record_clicked(self) -> None:
        if self.recorder.is_recording:
            self.recorder.end_recording()
        elif not self.recorder.is_playing and self._countdown == 0:
            self._countdown = 3
            self.record_button.state(["disabled"])
            self._countdown_tick()

    def _countdown_tick(self) -> None:
        if self._countdown > 0:
            self.status.set(f"準備錄製… {self._countdown}")
            self._countdown -= 1
            self.root.after(1000, self._countdown_tick)
            return
        self.record_button.state(["!disabled"])
        selected_monitor = max(1, self.monitor_combo.current() + 1)
        self.recorder.begin_recording(self.video_var.get(), selected_monitor)

    def _play_clicked(self) -> None:
        if self.recorder.is_recording or self.recorder.is_playing:
            return
        try:
            self.recorder.repeat_count = int(self.repeat_var.get())
            self.recorder.repeat_delay = float(self.delay_var.get())
            self.recorder.speed = float(self.speed_var.get())
        except (ValueError, tk.TclError):
            messagebox.showwarning(APP_NAME, "請輸入有效的回放設定。", parent=self.root)
            return
        self.recorder.play()

    def _save_clicked(self) -> None:
        if not self.recorder.events:
            messagebox.showinfo(APP_NAME, "目前沒有可儲存的操作。", parent=self.root)
            return
        suggested = self.recorder.macro_path or str(Path.cwd() / "我的操作.json")
        path = filedialog.asksaveasfilename(
            parent=self.root, title="儲存操作錄製", initialfile=Path(suggested).name,
            defaultextension=".json", filetypes=[("操作錄製", "*.json")],
        )
        if path:
            try:
                self.recorder.save(path)
            except Exception as exc:
                messagebox.showerror(APP_NAME, f"儲存失敗：{exc}", parent=self.root)

    def _load_clicked(self) -> None:
        path = filedialog.askopenfilename(
            parent=self.root, title="載入操作錄製", filetypes=[("操作錄製", "*.json")]
        )
        if path:
            try:
                self.recorder.load(path)
            except Exception as exc:
                messagebox.showerror(APP_NAME, f"載入失敗：{exc}", parent=self.root)

    def _selected_row(self) -> int | None:
        selected = self.table.selection()
        if not selected:
            return None
        try:
            return int(selected[0])
        except ValueError:
            return None

    def _delete_selected(self) -> None:
        row = self._selected_row()
        if row is not None and 0 <= row < len(self.recorder.events):
            del self.recorder.events[row]
            self.refresh_table()

    def _apply_delay(self) -> None:
        row = self._selected_row()
        if row is None or not 0 <= row < len(self.recorder.events):
            return
        try:
            delay = float(self.event_delay_var.get())
        except (ValueError, tk.TclError):
            return
        events = self.recorder.events
        previous = float(events[row - 1]["t"]) if row else 0.0
        shift = delay - (float(events[row]["t"]) - previous)
        for event in events[row:]:
            event["t"] = round(max(0.0, float(event["t"]) + shift), 4)
        self.refresh_table()

    def refresh_table(self) -> None:
        self.table.delete(*self.table.get_children())
        for row, event in enumerate(self.recorder.events):
            t, kind = float(event.get("t", 0)), event.get("type", "unknown")
            details = position = ""
            if kind == "mouse_move":
                details, position = "移動", f"{event.get('x')}, {event.get('y')}"
            elif kind == "mouse_button":
                details = f"{event.get('button')} {'按下' if event.get('pressed') else '放開'}"
                position = f"{event.get('x')}, {event.get('y')}"
            elif kind == "mouse_scroll":
                details = f"滾輪 Δ({event.get('dx')}, {event.get('dy')})"
                position = f"{event.get('x')}, {event.get('y')}"
            elif kind == "key":
                details = f"{key_label(event.get('key', {}))} {'按下' if event.get('action') == 'press' else '放開'}"
            self.table.insert("", "end", iid=str(row), values=(f"{t:.3f} 秒", kind.replace("_", " "), details, position))
        if self.recorder.events and not self.recorder.is_recording and not self.recorder.is_playing:
            self.play_button.state(["!disabled"])
        elif not self.recorder.events:
            self.play_button.state(["disabled"])

    def close(self) -> None:
        if self._countdown:
            self._countdown = 0
        if self.recorder.is_recording:
            self.recorder.end_recording()
        self.recorder.stop_playback()
        if self.recorder._playback_thread and self.recorder._playback_thread.is_alive():
            self.recorder._playback_thread.join(timeout=2)
        for listener in (self.recorder._mouse_listener, self.recorder._keyboard_listener):
            if listener:
                listener.stop()
        self.root.destroy()


def main() -> int:
    root = tk.Tk()
    MacroApp(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

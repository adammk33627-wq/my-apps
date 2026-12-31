# -*- coding: utf-8 -*-
"""
مسجل الشاشة - Screen Recorder (محدث)
- اختيار الشاشة والدقة وعدد الإطارات
- اختيار الصوت: بدون / صوت الحاسوب / الميكروفون / الاثنين معاً
- لقطة الشاشة مع مؤشر الفأرة
- اختصارات عامة تعمل بكفاءة
"""
import os
import sys
import time
import wave
import queue
import shutil
import tempfile
import datetime
import threading
import subprocess
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

# ---- دقة الشاشة الحقيقية على ويندوز (لازم قبل إنشاء النافذة) ----
try:
    import ctypes
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
except Exception:
    pass

import numpy as np
import cv2
import mss
import mss.tools

try:
    import pyautogui
    HAS_PYAUTOGUI = True
except Exception:
    HAS_PYAUTOGUI = False

try:
    import soundcard as sc
    HAS_AUDIO = True
except Exception:
    HAS_AUDIO = False

try:
    from pynput import keyboard
    HAS_HOTKEYS = True
except Exception:
    HAS_HOTKEYS = False

try:
    import imageio_ffmpeg
    FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
except Exception:
    FFMPEG = "ffmpeg"

# ====================== الإعدادات ======================
HOTKEYS = {
    "record": "<ctrl>+<alt>+r",   # بدء / إيقاف التسجيل
    "pause":  "<ctrl>+<alt>+p",   # إيقاف مؤقت / استئناف
    "shot":   "<ctrl>+<alt>+s",   # لقطة شاشة
}

RESOLUTIONS = {
    "الأصلية": None,
    "1080p": 1080,
    "720p": 720,
    "480p": 480,
    "360p": 360,
}
FPS_OPTIONS = ["10", "15", "24", "30", "60"]

AUDIO_MODES = {
    "بدون صوت": "none",
    "صوت الحاسوب": "system",
    "الميكروفون": "mic",
    "الصوتان معاً": "both",
}

SAMPLE_RATE = 48000
NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


def pretty_hotkey(h):
    return h.replace("<", "").replace(">", "").replace("+", " + ").title().replace(" + ", "+")


def to_stereo(a):
    if a.ndim == 1:
        a = a[:, None]
    if a.shape[1] == 1:
        a = np.repeat(a, 2, axis=1)
    elif a.shape[1] > 2:
        a = a[:, :2]
    return a.astype(np.float32)


class State:
    def __init__(self):
        self.stop = threading.Event()
        self.paused = threading.Event()


# ============================== الفيديو ==============================
class VideoWorker(threading.Thread):
    def __init__(self, monitor_idx, size, fps, path, state, mon_box):
        super().__init__(daemon=True)
        self.monitor_idx, self.size, self.fps = monitor_idx, size, fps
        self.path, self.state, self.mon_box = path, state, mon_box
        self.error = None

    def run(self):
        try:
            w, h = self.size
            mx, my = self.mon_box["left"], self.mon_box["top"]
            mw, mh = self.mon_box["width"], self.mon_box["height"]

            with mss.mss() as sct:
                mon = sct.monitors[self.monitor_idx]
                writer = cv2.VideoWriter(
                    self.path, cv2.VideoWriter_fourcc(*"mp4v"), self.fps, (w, h))
                if not writer.isOpened():
                    raise RuntimeError("تعذّر إنشاء ملف الفيديو")
                
                period = 1.0 / self.fps
                written = 0
                active = 0.0
                last = time.perf_counter()

                while not self.state.stop.is_set():
                    now = time.perf_counter()
                    if self.state.paused.is_set():
                        last = now
                        time.sleep(0.02)
                        continue
                    active += now - last
                    last = now

                    # التقاط الشاشة
                    img = np.array(sct.grab(mon))[:, :, :3]

                    # رسم مؤشر الفأرة إذا توفرت المكتبة
                    if HAS_PYAUTOGUI:
                        try:
                            px, py = pyautogui.position()
                            # التحقق من أن الماوس داخل الشاشة الحالية
                            if mx <= px < mx + mw and my <= py < my + mh:
                                rel_x = int((px - mx) * (img.shape[1] / mw))
                                rel_y = int((py - my) * (img.shape[0] / mh))
                                # رسم سهم بسيط معبر عن مؤشر الماوس
                                pts = np.array([
                                    [rel_x, rel_y],
                                    [rel_x, rel_y + 16],
                                    [rel_x + 4, rel_y + 12],
                                    [rel_x + 11, rel_y + 18],
                                    [rel_x + 13, rel_y + 16],
                                    [rel_x + 6, rel_y + 10],
                                    [rel_x + 12, rel_y + 10]
                                ], np.int32)
                                cv2.fillPoly(img, [pts], (255, 255, 255))
                                cv2.polylines(img, [pts], True, (0, 0, 0), 1)
                        except Exception:
                            pass

                    if (img.shape[1], img.shape[0]) != (w, h):
                        img = cv2.resize(img, (w, h), interpolation=cv2.INTER_AREA)
                    frame = np.ascontiguousarray(img)

                    target = int(active * self.fps) + 1
                    n = min(max(1, target - written), self.fps * 2)
                    for _ in range(n):
                        writer.write(frame)
                    written += n

                    rest = period - (time.perf_counter() - now)
                    if rest > 0:
                        time.sleep(rest)
                writer.release()
        except Exception as e:
            self.error = e


# ============================== الصوت ==============================
class AudioWorker(threading.Thread):
    def __init__(self, device_name, loopback, path, state):
        super().__init__(daemon=True)
        self.device_name, self.loopback = device_name, loopback
        self.path, self.state = path, state
        self.frames = 0
        self.error = None

    def run(self):
        try:
            mic = sc.get_microphone(id=self.device_name, include_loopback=self.loopback)
            with wave.open(self.path, "wb") as wf:
                wf.setnchannels(2)
                wf.setsampwidth(2)
                wf.setframerate(SAMPLE_RATE)
                with mic.recorder(samplerate=SAMPLE_RATE) as rec:
                    while not self.state.stop.is_set():
                        data = rec.record(numframes=SAMPLE_RATE // 10)
                        if self.state.paused.is_set():
                            continue
                        data = to_stereo(data)
                        pcm = (np.clip(data, -1, 1) * 32767).astype(np.int16)
                        wf.writeframes(pcm.tobytes())
                        self.frames += len(pcm)
        except Exception as e:
            self.error = e


class SilencePlayer(threading.Thread):
    def __init__(self, speaker_name, state):
        super().__init__(daemon=True)
        self.speaker_name, self.state = speaker_name, state

    def run(self):
        try:
            spk = sc.get_speaker(self.speaker_name)
            silence = np.zeros((SAMPLE_RATE // 10, spk.channels), dtype=np.float32)
            with spk.player(samplerate=SAMPLE_RATE) as p:
                while not self.state.stop.is_set():
                    p.play(silence)
        except Exception:
            pass


# ============================== الواجهة ==============================
class App:
    def __init__(self, root):
        self.root = root
        root.title("مسجل الشاشة الاحترافي")
        # تم تكبير النافذة لتغطي مساحة أكبر ومريحة للعين كأي تطبيق حاسوب نظامي
        root.geometry("520x720")
        root.minsize(480, 650)

        self.q = queue.Queue()
        self.recording = False
        self.busy = False
        self.state = None
        self.rec_start = 0.0
        self.pause_acc = 0.0
        self.pause_start = None

        self.out_dir = tk.StringVar(
            value=os.path.join(os.path.expanduser("~"), "Videos", "ScreenRecorder"))
        self.minimize_var = tk.BooleanVar(value=True)

        self.build_ui()
        self.start_hotkeys()
        self.poll()
        root.protocol("WM_DELETE_WINDOW", self.on_close)

    def build_ui(self):
        # استخدام نظام تخطيط مرن يسمح بتمدد العناصر بانسجام
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(4, weight=1)

        pad = {"padx": 12, "pady": 6}

        def create_labeled_row(parent, r, text, widget):
            lbl = ttk.Label(parent, text=text)
            lbl.grid(row=r, column=1, sticky="e", padx=8, pady=6)
            widget.grid(row=r, column=0, sticky="ew", padx=8, pady=6)
            parent.columnconfigure(0, weight=1)

        # --- إعدادات الفيديو ---
        f1 = ttk.LabelFrame(self.root, text=" إعدادات الفيديو ")
        f1.pack(fill="x", **pad)

        with mss.mss() as sct:
            self.mon_map = {}
            for i, m in enumerate(sct.monitors):
                if i == 0:
                    label = f"كل الشاشات ({m['width']}x{m['height']})"
                else:
                    label = f"الشاشة {i} ({m['width']}x{m['height']})"
                self.mon_map[label] = i
        labels = list(self.mon_map.keys())
        default_mon = labels[1] if len(labels) > 1 else labels[0]

        self.mon_cb = ttk.Combobox(f1, values=labels, state="readonly")
        self.mon_cb.set(default_mon)
        create_labeled_row(f1, 0, "الشاشة:", self.mon_cb)

        self.res_cb = ttk.Combobox(f1, values=list(RESOLUTIONS.keys()), state="readonly")
        self.res_cb.set("الأصلية")
        create_labeled_row(f1, 1, "دقة التسجيل:", self.res_cb)

        self.fps_cb = ttk.Combobox(f1, values=FPS_OPTIONS, state="readonly")
        self.fps_cb.set("30")
        create_labeled_row(f1, 2, "الإطارات/ثانية:", self.fps_cb)

        # --- إعدادات الصوت ---
        f2 = ttk.LabelFrame(self.root, text=" إعدادات الصوت ")
        f2.pack(fill="x", **pad)

        self.audio_cb = ttk.Combobox(f2, values=list(AUDIO_MODES.keys()), state="readonly")
        self.audio_cb.set("صوت الحاسوب" if HAS_AUDIO else "بدون صوت")
        create_labeled_row(f2, 0, "مصدر الصوت:", self.audio_cb)
        self.audio_cb.bind("<<ComboboxSelected>>", lambda e: self.refresh_audio_state())

        speakers, mics, def_spk, def_mic = [], [], "", ""
        if HAS_AUDIO:
            try:
                speakers = [s.name for s in sc.all_speakers()]
                mics = [m.name for m in sc.all_microphones(include_loopback=False)]
                def_spk = sc.default_speaker().name
                def_mic = sc.default_microphone().name
            except Exception:
                pass

        self.spk_cb = ttk.Combobox(f2, values=speakers, state="readonly")
        self.spk_cb.set(def_spk)
        create_labeled_row(f2, 1, "سماعات الحاسوب:", self.spk_cb)

        self.mic_cb = ttk.Combobox(f2, values=mics, state="readonly")
        self.mic_cb.set(def_mic)
        create_labeled_row(f2, 2, "الميكروفون:", self.mic_cb)

        if not HAS_AUDIO:
            ttk.Label(f2, text="مكتبة soundcard غير مثبّتة، الصوت معطّل",
                      foreground="red").grid(row=3, column=0, columnspan=2, pady=4)
            self.audio_cb.configure(state="disabled")
        self.refresh_audio_state()

        # --- مسار الحفظ ---
        f3 = ttk.LabelFrame(self.root, text=" مكان الحفظ ")
        f3.pack(fill="x", **pad)
        f3.columnconfigure(0, weight=1)
        ttk.Entry(f3, textvariable=self.out_dir).grid(row=0, column=0, sticky="ew", padx=8, pady=6)
        ttk.Button(f3, text="استعراض...", command=self.choose_dir).grid(row=0, column=1, padx=8)
        ttk.Checkbutton(f3, text="تصغير النافذة تلقائياً عند بدء التسجيل",
                        variable=self.minimize_var).grid(row=1, column=0, columnspan=2,
                                                         sticky="e", padx=8, pady=4)

        # --- أزرار التحكم والعدّاد ---
        f4 = ttk.Frame(self.root)
        f4.pack(fill="x", padx=12, pady=10)
        
        self.timer_lbl = ttk.Label(f4, text="00:00:00", font=("Segoe UI", 28, "bold"))
        self.timer_lbl.pack(pady=4)
        self.status_lbl = ttk.Label(f4, text="جاهز للتسجيل", foreground="gray", font=("Segoe UI", 10))
        self.status_lbl.pack(pady=2)

        self.rec_btn = ttk.Button(f4, text="● بدء التسجيل", command=self.toggle_record)
        self.rec_btn.pack(fill="x", pady=6, ipady=8)
        
        btn_frame = ttk.Frame(f4)
        btn_frame.pack(fill="x", pady=2)
        btn_frame.columnconfigure(0, weight=1)
        btn_frame.columnconfigure(1, weight=1)

        self.pause_btn = ttk.Button(btn_frame, text="⏸ إيقاف مؤقت", command=self.toggle_pause, state="disabled")
        self.pause_btn.grid(row=0, column=0, sticky="ew", padx=(0, 4), ipady=4)
        
        ttk.Button(btn_frame, text="📷 لقطة شاشة", command=self.screenshot).grid(row=0, column=1, sticky="ew", padx=(4, 0), ipady=4)
        
        ttk.Button(f4, text="📂 فتح مجلد الحفظ", command=self.open_dir).pack(fill="x", pady=4, ipady=3)

        # --- لوحة معلومات الاختصارات ---
        f5 = ttk.LabelFrame(self.root, text=" اختصارات لوحة المفاتيح العامة ")
        f5.pack(fill="x", **pad)
        hotkey_text = (f"• بدء / إيقاف التسجيل:  {pretty_hotkey(HOTKEYS['record'])}\n"
                       f"• إيقاف مؤقت / استئناف: {pretty_hotkey(HOTKEYS['pause'])}\n"
                       f"• التقاط صورة شاشة:    {pretty_hotkey(HOTKEYS['shot'])}")
        if not HAS_HOTKEYS:
            hotkey_text = "مكتبة pynput غير مثبّتة، الاختصارات معطّلة."
        ttk.Label(f5, text=hotkey_text, justify="left").pack(padx=10, pady=8, anchor="w")

    def refresh_audio_state(self):
        mode = AUDIO_MODES.get(self.audio_cb.get(), "none")
        self.spk_cb.configure(state="readonly" if mode in ("system", "both") else "disabled")
        self.mic_cb.configure(state="readonly" if mode in ("mic", "both") else "disabled")

    def set_settings_enabled(self, enabled):
        st = "readonly" if enabled else "disabled"
        for cb in (self.mon_cb, self.res_cb, self.fps_cb):
            cb.configure(state=st)
        if HAS_AUDIO:
            self.audio_cb.configure(state=st)
            if enabled:
                self.refresh_audio_state()
            else:
                self.spk_cb.configure(state="disabled")
                self.mic_cb.configure(state="disabled")

    # ---------- الاختصارات العامة ----------
    def start_hotkeys(self):
        self.listener = None
        if not HAS_HOTKEYS:
            return
        try:
            self.listener = keyboard.GlobalHotKeys({
                HOTKEYS["record"]: lambda: self.q.put(("toggle",)),
                HOTKEYS["pause"]: lambda: self.q.put(("pause",)),
                HOTKEYS["shot"]: lambda: self.q.put(("shot",)),
            })
            self.listener.start()
        except Exception:
            self.listener = None

    def poll(self):
        try:
            while True:
                msg = self.q.get_nowait()
                if msg[0] == "toggle":
                    self.toggle_record()
                elif msg[0] == "pause":
                    self.toggle_pause()
                elif msg[0] == "shot":
                    self.screenshot()
                elif msg[0] == "done":
                    self.on_done(msg[1], msg[2])
        except queue.Empty:
            pass
        self.update_timer()
        self.root.after(100, self.poll)

    # ---------- المؤقت ----------
    def elapsed(self):
        if not self.recording:
            return 0.0
        t = time.perf_counter() - self.rec_start - self.pause_acc
        if self.pause_start is not None:
            t -= time.perf_counter() - self.pause_start
        return max(0.0, t)

    def update_timer(self):
        t = self.elapsed() if self.recording else None
        if t is not None:
            self.timer_lbl.config(text="%02d:%02d:%02d" % (t // 3600, t % 3600 // 60, t % 60))

    # ---------- التسجيل ----------
    def toggle_record(self):
        if self.busy:
            return
        if self.recording:
            self.stop_recording()
        else:
            self.start_recording()

    def compute_size(self, mon_w, mon_h):
        target = RESOLUTIONS[self.res_cb.get()]
        if target is None or target >= mon_h:
            w, h = mon_w, mon_h
        else:
            h = target
            w = int(round(mon_w * target / mon_h))
        return w - w % 2, h - h % 2

    def start_recording(self):
        mode = AUDIO_MODES.get(self.audio_cb.get(), "none")
        idx = self.mon_map[self.mon_cb.get()]
        fps = int(self.fps_cb.get())
        with mss.mss() as sct:
            mon = sct.monitors[idx]
        size = self.compute_size(mon["width"], mon["height"])

        os.makedirs(self.out_dir.get(), exist_ok=True)
        self.tmp = tempfile.mkdtemp(prefix="screenrec_")
        self.state = State()
        
        # تمرير إحداثيات الشاشة لـ VideoWorker لتعقب الماوس بدقة
        self.video = VideoWorker(idx, size, fps, os.path.join(self.tmp, "video.mp4"), self.state, mon)

        self.audios, self.keepalive = [], None
        if HAS_AUDIO and mode in ("system", "both") and self.spk_cb.get():
            self.audios.append(AudioWorker(self.spk_cb.get(), True,
                                           os.path.join(self.tmp, "system.wav"), self.state))
            self.keepalive = SilencePlayer(self.spk_cb.get(), self.state)
        if HAS_AUDIO and mode in ("mic", "both") and self.mic_cb.get():
            self.audios.append(AudioWorker(self.mic_cb.get(), False,
                                           os.path.join(self.tmp, "mic.wav"), self.state))

        if self.keepalive:
            self.keepalive.start()
        for a in self.audios:
            a.start()
        self.video.start()

        self.recording = True
        self.rec_start = time.perf_counter()
        self.pause_acc, self.pause_start = 0.0, None

        self.rec_btn.config(text="■ إيقاف التسجيل")
        self.pause_btn.config(state="normal", text="⏸ إيقاف مؤقت")
        self.set_settings_enabled(False)
        self.status_lbl.config(text="● جارٍ التسجيل...", foreground="red")
        if self.minimize_var.get():
            self.root.iconify()

    def toggle_pause(self):
        if not self.recording or self.busy:
            return
        if self.state.paused.is_set():
            self.pause_acc += time.perf_counter() - self.pause_start
            self.pause_start = None
            self.state.paused.clear()
            self.pause_btn.config(text="⏸ إيقاف مؤقت")
            self.status_lbl.config(text="● جارٍ التسجيل...", foreground="red")
        else:
            self.pause_start = time.perf_counter()
            self.state.paused.set()
            self.pause_btn.config(text="▶ استئناف")
            self.status_lbl.config(text="⏸ متوقف مؤقتاً", foreground="orange")

    def stop_recording(self):
        self.state.stop.set()
        self.busy = True
        self.recording = False
        self.rec_btn.config(state="disabled")
        self.pause_btn.config(state="disabled")
        self.status_lbl.config(text="جارٍ حفظ ومعالجة الفيديو، انتظر...", foreground="blue")
        threading.Thread(target=self.finalize, daemon=True).start()

    def finalize(self):
        warn = []
        out = None
        try:
            self.video.join()
            for a in self.audios:
                a.join()
            if self.keepalive:
                self.keepalive.join()

            if self.video.error:
                raise RuntimeError(f"خطأ في الفيديو: {self.video.error}")

            wavs = []
            for a in self.audios:
                if a.error:
                    warn.append(f"مشكلة في الصوت: {a.error}")
                if a.frames > 0:
                    wavs.append(a.path)

            stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
            out = os.path.join(self.out_dir.get(), f"Recording_{stamp}.mp4")
            video_tmp = os.path.join(self.tmp, "video.mp4")

            cmd = [FFMPEG, "-y", "-i", video_tmp]
            for w in wavs:
                cmd += ["-i", w]
            if len(wavs) == 2:
                cmd += ["-filter_complex",
                        "[1:a][2:a]amix=inputs=2:duration=longest,volume=2,"
                        "alimiter=limit=0.95,apad[a]",
                        "-map", "0:v", "-map", "[a]"]
            elif len(wavs) == 1:
                cmd += ["-map", "0:v", "-map", "1:a", "-af", "apad"]
            cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
                    "-pix_fmt", "yuv420p"]
            if wavs:
                cmd += ["-c:a", "aac", "-b:a", "192k", "-shortest"]
            cmd += ["-movflags", "+faststart", out]

            try:
                r = subprocess.run(cmd, capture_output=True, creationflags=NO_WINDOW)
                ok = r.returncode == 0 and os.path.exists(out)
            except Exception as e:
                ok = False
                warn.append(f"تعذّر تشغيل ffmpeg: {e}")

            if not ok:
                out = out.replace(".mp4", "_noaudio.mp4")
                shutil.copy(video_tmp, out)
                warn.append("فشل دمج الصوت، تم حفظ الفيديو بدون صوت.")
        except Exception as e:
            out = None
            warn.append(str(e))
        finally:
            shutil.rmtree(getattr(self, "tmp", ""), ignore_errors=True)
        self.q.put(("done", out, "\n".join(warn)))

    def on_done(self, path, warn):
        self.busy = False
        self.recording = False
        self.rec_btn.config(text="● بدء التسجيل", state="normal")
        self.pause_btn.config(state="disabled", text="⏸ إيقاف مؤقت")
        self.set_settings_enabled(True)
        self.root.deiconify()
        if path:
            self.status_lbl.config(text="تم الحفظ بنجاح ✔", foreground="green")
            msg = f"تم حفظ الفيديو في:\n{path}"
            if warn:
                msg += f"\n\nملاحظات:\n{warn}"
            messagebox.showinfo("انتهى التسجيل", msg)
        else:
            self.status_lbl.config(text="حدث خطأ", foreground="red")
            messagebox.showerror("خطأ", warn or "فشل حفظ الفيديو")

    # ---------- لقطة الشاشة مع المؤشر ----------
    def screenshot(self):
        idx = self.mon_map[self.mon_cb.get()]
        was_visible = self.root.state() == "normal"
        if was_visible:
            self.root.withdraw()

        def shoot():
            try:
                os.makedirs(self.out_dir.get(), exist_ok=True)
                stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
                path = os.path.join(self.out_dir.get(), f"Screenshot_{stamp}.png")
                
                with mss.mss() as sct:
                    mon = sct.monitors[idx]
                    shot = sct.grab(mon)
                    img = np.array(shot)[:, :, :3]
                    
                    if HAS_PYAUTOGUI:
                        try:
                            px, py = pyautogui.position()
                            if mon["left"] <= px < mon["left"] + mon["width"] and mon["top"] <= py < mon["top"] + mon["height"]:
                                rel_x = int((px - mon["left"]) * (img.shape[1] / mon["width"]))
                                rel_y = int((py - mon["top"]) * (img.shape[0] / mon["height"]))
                                pts = np.array([
                                    [rel_x, rel_y],
                                    [rel_x, rel_y + 16],
                                    [rel_x + 4, rel_y + 12],
                                    [rel_x + 11, rel_y + 18],
                                    [rel_x + 13, rel_y + 16],
                                    [rel_x + 6, rel_y + 10],
                                    [rel_x + 12, rel_y + 10]
                                ], np.int32)
                                cv2.fillPoly(img, [pts], (255, 255, 255))
                                cv2.polylines(img, [pts], True, (0, 0, 0), 1)
                        except Exception:
                            pass
                            
                    cv2.imwrite(path, img)

                self.status_lbl.config(text="تم حفظ لقطة الشاشة ✔", foreground="green")
            except Exception as e:
                self.status_lbl.config(text=f"فشلت اللقطة: {e}", foreground="red")
            finally:
                if was_visible:
                    self.root.deiconify()

        self.root.after(350, shoot)

    def choose_dir(self):
        d = filedialog.askdirectory(initialdir=self.out_dir.get())
        if d:
            self.out_dir.set(d)

    def open_dir(self):
        d = self.out_dir.get()
        os.makedirs(d, exist_ok=True)
        try:
            if os.name == "nt":
                os.startfile(d)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", d])
            else:
                subprocess.Popen(["xdg-open", d])
        except Exception:
            pass

    def on_close(self):
        if self.recording or self.busy:
            messagebox.showwarning("تنبيه", "أوقف التسجيل أولاً ثم أغلق البرنامج.")
            return
        if self.listener:
            self.listener.stop()
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    App(root)
    root.mainloop()
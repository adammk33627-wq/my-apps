import os
import sys
import shutil
import threading
import queue
import subprocess
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

# Install yt-dlp automatically if it is missing.
try:
    import yt_dlp
except ImportError:
    try:
        subprocess.check_call([
            sys.executable, "-m", "pip", "install", "--quiet", "--upgrade", "yt-dlp"
        ])
        import yt_dlp
    except Exception as exc:
        _root = tk.Tk()
        _root.withdraw()
        messagebox.showerror(
            "Installation error",
            "Could not install yt-dlp.\n\n"
            "Install it with:\npython -m pip install -U yt-dlp\n\n"
            + str(exc)
        )
        _root.destroy()
        raise SystemExit(1)


def find_ffmpeg():
    """Find and verify FFmpeg in the app folder or Windows PATH."""
    base_dir = os.path.dirname(os.path.abspath(__file__))
    candidates = [
        os.path.join(base_dir, "ffmpeg.exe"),
        os.path.join(base_dir, "ffmpeg", "bin", "ffmpeg.exe"),
        os.path.join(base_dir, "bin", "ffmpeg.exe"),
        shutil.which("ffmpeg"),
    ]

    for candidate in candidates:
        if not candidate or not os.path.isfile(candidate):
            continue
        try:
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            result = subprocess.run(
                [candidate, "-version"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=8,
                creationflags=creationflags
            )
            if result.returncode == 0:
                return candidate
        except Exception:
            continue

    return None


def format_duration(seconds):
    if seconds is None:
        return "--:--"
    try:
        seconds = max(0, int(seconds))
        hours, rem = divmod(seconds, 3600)
        minutes, secs = divmod(rem, 60)
        return f"{hours:02d}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"
    except (TypeError, ValueError):
        return "--:--"


def format_speed(speed):
    if not speed:
        return "--"
    if speed >= 1024 * 1024:
        return f"{speed / (1024 * 1024):.2f} MB/s"
    return f"{speed / 1024:.1f} KB/s"


class VideoDownloader:
    def __init__(self, root):
        self.root = root
        self.root.title("Video Downloader")
        self.root.geometry("780x650")
        self.root.minsize(700, 590)
        self.root.configure(bg="#171923")

        self.download_folder = os.path.join(os.path.expanduser("~"), "Downloads")
        self.events = queue.Queue()
        self.stop_event = threading.Event()
        self.busy = False

        self.setup_style()
        self.create_interface()
        self.root.after(100, self.process_events)

    def setup_style(self):
        style = ttk.Style()
        style.theme_use("clam")
        style.configure(
            "TCombobox",
            fieldbackground="#252936",
            background="#252936",
            foreground="white"
        )
        style.configure(
            "Horizontal.TProgressbar",
            background="#6C63FF",
            troughcolor="#252936",
            bordercolor="#252936"
        )

    def create_interface(self):
        tk.Label(
            self.root, text="VIDEO DOWNLOADER",
            font=("Segoe UI", 24, "bold"),
            bg="#171923", fg="#8B83FF"
        ).pack(pady=(20, 5))

        tk.Label(
            self.root, text="تحميل الفيديوهات والصوتيات بسهولة",
            font=("Segoe UI", 11),
            bg="#171923", fg="#A0A4B8"
        ).pack(pady=(0, 18))

        main = tk.Frame(self.root, bg="#202330", padx=22, pady=20)
        main.pack(fill="both", expand=True, padx=20, pady=(0, 20))

        self.add_label(main, "رابط الفيديو")
        url_frame = tk.Frame(main, bg="#202330")
        url_frame.pack(fill="x", pady=(5, 15))

        self.url_entry = tk.Entry(
            url_frame, font=("Segoe UI", 12),
            bg="#252936", fg="white",
            insertbackground="white", relief="flat"
        )
        self.url_entry.pack(side="left", fill="x", expand=True, ipady=10)

        self.info_button = self.make_button(
            url_frame, "جلب المعلومات", self.get_info, "#4541A5"
        )
        self.info_button.pack(side="right", padx=(8, 0))

        self.add_label(main, "مكان حفظ الملفات")
        folder_frame = tk.Frame(main, bg="#202330")
        folder_frame.pack(fill="x", pady=(5, 15))

        self.folder_label = tk.Label(
            folder_frame, text=self.download_folder,
            font=("Segoe UI", 10), bg="#252936",
            fg="#D6D8E5", anchor="w", padx=10
        )
        self.folder_label.pack(side="left", fill="x", expand=True, ipady=8)

        self.make_button(
            folder_frame, "اختيار مجلد", self.choose_folder, "#4541A5"
        ).pack(side="right", padx=(8, 0))

        options_frame = tk.Frame(main, bg="#202330")
        options_frame.pack(fill="x", pady=(0, 15))

        quality_frame = tk.Frame(options_frame, bg="#202330")
        quality_frame.pack(side="left", fill="x", expand=True, padx=(0, 10))
        self.add_label(quality_frame, "دقة الفيديو")

        self.quality = ttk.Combobox(
            quality_frame,
            values=[
                "أفضل جودة", "2160p (4K)", "1440p (2K)",
                "1080p (Full HD)", "720p (HD)", "480p", "360p"
            ],
            state="readonly", font=("Segoe UI", 11)
        )
        self.quality.current(0)
        self.quality.pack(fill="x", pady=(5, 0), ipady=5)

        type_frame = tk.Frame(options_frame, bg="#202330")
        type_frame.pack(side="right", fill="x", expand=True)
        self.add_label(type_frame, "نوع الملف")

        self.media_type = ttk.Combobox(
            type_frame, values=["فيديو MP4", "صوت MP3"],
            state="readonly", font=("Segoe UI", 11)
        )
        self.media_type.current(0)
        self.media_type.pack(fill="x", pady=(5, 0), ipady=5)

        self.add_label(main, "معلومات الفيديو")
        self.info_text = tk.Label(
            main, text="ضع رابط الفيديو ثم اضغط جلب المعلومات",
            font=("Segoe UI", 10), bg="#252936",
            fg="#A0A4B8", anchor="w", justify="left",
            padx=12, pady=12
        )
        self.info_text.pack(fill="x", pady=(5, 15))

        self.add_label(main, "حالة التحميل")
        self.progress = ttk.Progressbar(
            main, style="Horizontal.TProgressbar",
            mode="determinate", maximum=100
        )
        self.progress.pack(fill="x", pady=(8, 5))

        self.status = tk.Label(
            main, text="جاهز", font=("Segoe UI", 10),
            bg="#202330", fg="#A0A4B8", anchor="w"
        )
        self.status.pack(fill="x", pady=(0, 15))

        buttons = tk.Frame(main, bg="#202330")
        buttons.pack(fill="x")

        self.download_button = self.make_button(
            buttons, "بدء التحميل", self.start_download, "#625BDB"
        )
        self.download_button.pack(side="left", fill="x", expand=True, padx=(0, 8))

        self.stop_button = self.make_button(
            buttons, "إيقاف التحميل", self.stop_download, "#A33D52"
        )
        self.stop_button.pack(side="right", fill="x", expand=True, padx=(8, 0))
        self.stop_button.config(state="disabled")

    def add_label(self, parent, text):
        tk.Label(
            parent, text=text, font=("Segoe UI", 11, "bold"),
            bg="#202330", fg="white", anchor="w"
        ).pack(fill="x")

    def make_button(self, parent, text, command, color):
        return tk.Button(
            parent, text=text, command=command,
            font=("Segoe UI", 10, "bold"),
            bg=color, fg="white",
            activebackground=color, activeforeground="white",
            relief="flat", cursor="hand2", padx=15, pady=10
        )

    def choose_folder(self):
        folder = filedialog.askdirectory(
            initialdir=self.download_folder,
            title="اختر مجلد التحميل"
        )
        if folder:
            self.download_folder = folder
            self.folder_label.config(text=folder)

    def get_info(self):
        url = self.url_entry.get().strip()
        if not url:
            messagebox.showwarning("تنبيه", "أدخل رابط الفيديو أولا")
            return
        if self.busy:
            return

        self.busy = True
        self.info_button.config(state="disabled")
        self.status.config(text="جاري جلب معلومات الفيديو...")
        threading.Thread(target=self.info_worker, args=(url,), daemon=True).start()

    def info_worker(self, url):
        try:
            options = {"quiet": True, "no_warnings": True, "skip_download": True}
            with yt_dlp.YoutubeDL(options) as ydl:
                info = ydl.extract_info(url, download=False)

            title = info.get("title", "غير معروف")
            duration = info.get("duration")
            views = info.get("view_count") or 0
            heights = [
                f.get("height") for f in info.get("formats", [])
                if f.get("height")
            ]
            self.events.put(("info_success", title, duration, views, max(heights, default=0)))
        except Exception as exc:
            self.events.put(("error", str(exc)))

    def start_download(self):
        url = self.url_entry.get().strip()
        if not url:
            messagebox.showwarning("تنبيه", "أدخل رابط الفيديو")
            return
        if self.busy:
            return

        self.busy = True
        self.stop_event.clear()
        self.progress["value"] = 0
        self.download_button.config(state="disabled")
        self.info_button.config(state="disabled")
        self.stop_button.config(state="normal")
        self.status.config(text="جاري تجهيز التحميل...")
        threading.Thread(target=self.download_worker, args=(url,), daemon=True).start()

    def download_worker(self, url):
        try:
            selected_quality = self.quality.get()
            is_audio = self.media_type.get() == "صوت MP3"

            quality_map = {
                "2160p (4K)": 2160,
                "1440p (2K)": 1440,
                "1080p (Full HD)": 1080,
                "720p (HD)": 720,
                "480p": 480,
                "360p": 360
            }
            height = quality_map.get(selected_quality)
            ffmpeg_path = find_ffmpeg()

            # MP3 extraction and separate video/audio streams require FFmpeg.
            if is_audio and not ffmpeg_path:
                self.events.put((
                    "error",
                    "لتحميل MP3 تحتاج إلى FFmpeg.\n"
                    "ضع ffmpeg.exe بجانب السكريبت أو داخل ffmpeg\\bin."
                ))
                return

            if is_audio:
                format_string = "bestaudio/best"
            elif ffmpeg_path:
                # Prefer MP4 video + M4A audio for reliable MP4 merging.
                # Fallbacks also select a format containing audio.
                if height:
                    format_string = (
                        f"bestvideo[height<={height}][ext=mp4]+bestaudio[ext=m4a]/"
                        f"best[height<={height}][ext=mp4]/"
                        f"best[height<={height}]/best"
                    )
                else:
                    format_string = (
                        "bestvideo[ext=mp4]+bestaudio[ext=m4a]/"
                        "best[ext=mp4]/best"
                    )
            else:
                # Without FFmpeg, select a combined stream containing audio.
                if height:
                    format_string = f"best[height<={height}]/best"
                else:
                    format_string = "best"

            options = {
                "format": format_string,
                "outtmpl": os.path.join(
                    self.download_folder, "%(title)s.%(ext)s"
                ),
                "noplaylist": True,
                "quiet": True,
                "no_warnings": True,
                "progress_hooks": [self.progress_hook],
                "continuedl": True,
                "windowsfilenames": True,
                "retries": 5,
                "fragment_retries": 5,
            }

            if ffmpeg_path:
                options["ffmpeg_location"] = ffmpeg_path
                options["merge_output_format"] = "mp4"

            if is_audio:
                options["postprocessors"] = [{
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": "192"
                }]

            with yt_dlp.YoutubeDL(options) as ydl:
                ydl.download([url])

            if self.stop_event.is_set():
                self.events.put(("stopped", ""))
            else:
                self.events.put(("download_success", ""))

        except Exception as exc:
            if self.stop_event.is_set():
                self.events.put(("stopped", ""))
            else:
                self.events.put(("error", str(exc)))

    def progress_hook(self, data):
        if self.stop_event.is_set():
            raise yt_dlp.utils.DownloadError("تم إيقاف التحميل")

        if data.get("status") == "downloading":
            downloaded = data.get("downloaded_bytes", 0)
            total = data.get("total_bytes") or data.get("total_bytes_estimate")
            speed = data.get("speed")
            eta = data.get("eta")
            percent = (downloaded / total * 100) if total else 0

            self.events.put((
                "progress", percent, format_speed(speed),
                format_duration(eta) if eta is not None else "--"
            ))

        elif data.get("status") == "finished":
            self.events.put(("progress", 100, "جاري دمج الملفات...", "--"))

    def process_events(self):
        try:
            while True:
                event = self.events.get_nowait()
                event_type = event[0]

                if event_type == "info_success":
                    _, title, duration, views, height = event
                    self.info_text.config(
                        text=(
                            f"العنوان: {title}\n"
                            f"المدة: {format_duration(duration)}\n"
                            f"المشاهدات: {views:,}\n"
                            f"أعلى دقة متاحة: {height}p"
                        ),
                        fg="white"
                    )
                    self.status.config(text="تم جلب المعلومات")
                    self.busy = False
                    self.info_button.config(state="normal")

                elif event_type == "progress":
                    _, percent, speed, eta = event
                    self.progress["value"] = percent
                    self.status.config(
                        text=f"{percent:.1f}% | السرعة: {speed} | المتبقي: {eta}"
                    )

                elif event_type == "download_success":
                    self.progress["value"] = 100
                    self.status.config(text="اكتمل التحميل بنجاح")
                    self.reset_controls()
                    messagebox.showinfo("اكتمل", "تم تحميل الملف بنجاح")

                elif event_type == "stopped":
                    self.status.config(text="تم إيقاف التحميل")
                    self.reset_controls()

                elif event_type == "error":
                    _, error = event
                    self.status.config(text="حدث خطأ أثناء العملية")
                    self.reset_controls()
                    messagebox.showerror("خطأ", error)

        except queue.Empty:
            pass

        self.root.after(100, self.process_events)

    def reset_controls(self):
        self.busy = False
        self.download_button.config(state="normal")
        self.info_button.config(state="normal")
        self.stop_button.config(state="disabled")

    def stop_download(self):
        if self.busy:
            self.stop_event.set()
            self.status.config(text="جاري إيقاف التحميل...")
            self.stop_button.config(state="disabled")


if __name__ == "__main__":
    root = tk.Tk()
    app = VideoDownloader(root)
    root.mainloop()

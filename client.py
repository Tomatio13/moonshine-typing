#!/usr/bin/env python3
import argparse
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import tomllib
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pyperclip
from setproctitle import setproctitle

try:
    from moonshine_voice import MicTranscriber, TranscriptEventListener, get_model_for_language
except ImportError as exc:  # pragma: no cover - exercised in runtime setup
    MicTranscriber = None
    get_model_for_language = None

    class TranscriptEventListener:  # type: ignore[no-redef]
        pass

    MOONSHINE_IMPORT_ERROR: ImportError | None = exc
else:
    MOONSHINE_IMPORT_ERROR = None


DEFAULT_OUTPUT_MODE = "clipboard"
DEFAULT_SAMPLE_RATE = 16000
DEFAULT_BLOCK_SIZE = 1024
DEFAULT_LANGUAGE = "ja"
DEFAULT_UPDATE_INTERVAL = 0.25
DEFAULT_PREVIEW_MODE = "electron"
DEFAULT_THEME = "light"
DEFAULT_BROWSER_PREVIEW_HOST = "127.0.0.1"
DEFAULT_BROWSER_PREVIEW_PORT = 8765
DEFAULT_CONFIG_DIR = "moonshine-typing"
PROCESS_TITLE = "moonshine-typing-client"
SUPPORTED_LANGUAGES = ("ja", "en")
CLIPBOARD_NOTIFY_SOUND_PATH = "/usr/share/sounds/Yaru/stereo/battery-low.oga"
CLIPBOARD_NOTIFY_SOUND_CMD = [
    "cvlc",
    "--aout=pulse",
    "--gain=0.15",
    CLIPBOARD_NOTIFY_SOUND_PATH,
    "--play-and-exit",
]


class MoonshineTypingClient:
    def __init__(
        self,
        output_mode: str,
        sample_rate: int,
        block_size: int,
        language: str,
        update_interval: float,
        preview_mode: str,
        theme: str,
    ) -> None:
        if output_mode != "clipboard":
            raise ValueError("Invalid output mode: only clipboard is supported")

        valid_preview_modes = ["none", "terminal", "browser", "electron"]
        if preview_mode not in valid_preview_modes:
            raise ValueError(
                f"Invalid preview mode: {preview_mode}. Valid modes: {valid_preview_modes}"
            )

        valid_themes = ["light", "dark"]
        if theme not in valid_themes:
            raise ValueError(f"Invalid theme: {theme}. Valid themes: {valid_themes}")

        if language not in SUPPORTED_LANGUAGES:
            raise ValueError(
                f"Invalid language: {language}. Valid languages: {SUPPORTED_LANGUAGES}"
            )

        self.output_mode = output_mode
        self.sample_rate = sample_rate
        self.block_size = block_size
        self.language = language
        self.update_interval = update_interval
        self.preview_mode = preview_mode
        self.theme = theme

        self.running = True
        self.is_recording = False
        self.status_lock = threading.Lock()

        self.preview_server: PreviewHttpServer | None = None
        self.electron_process: subprocess.Popen[str] | None = None
        self.session_done = threading.Event()
        self.mic_transcriber: Any | None = None

        self.completed_lines: list[tuple[int, str]] = []
        self.current_line_id: int | None = None
        self.current_line_text = ""
        self.final_text = ""
        self.preview_text = ""
        self.last_output_latency_ms: float | None = None

    def create_transcriber(self) -> Any:
        assert MicTranscriber is not None
        assert get_model_for_language is not None
        model_path, model_arch = get_model_for_language(self.language)
        transcriber = MicTranscriber(
            model_path=model_path,
            model_arch=model_arch,
            update_interval=self.update_interval,
            samplerate=self.sample_rate,
            blocksize=self.block_size,
        )
        transcriber.add_listener(MoonshineTranscriptListener(self))
        return transcriber

    def ensure_browser_preview_started(self) -> None:
        if self.preview_mode not in ("browser", "electron"):
            return
        if self.preview_server is not None:
            return

        self.preview_server = PreviewHttpServer(self)
        self.preview_server.start()
        print(f"Browser preview: {self.preview_server.url}")

    def ensure_electron_preview_started(self) -> None:
        if self.preview_mode != "electron":
            return
        if self.electron_process is not None and self.electron_process.poll() is None:
            return

        self.ensure_browser_preview_started()
        if self.preview_server is None:
            self.preview_mode = "browser"
            return

        electron_binary = shutil.which("electron")
        if electron_binary is None:
            print(
                "Electron preview disabled: electron executable was not found.",
                file=sys.stderr,
            )
            self.preview_mode = "browser"
            return

        preview_url = f"{self.preview_server.url}/?mode=electron"
        self.electron_process = subprocess.Popen(
            [
                electron_binary,
                str(Path(__file__).with_name("electron_preview") / "main.js"),
                f"--preview-url={preview_url}",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
        )

    def stop_browser_preview(self) -> None:
        if self.preview_server is not None:
            self.preview_server.stop()
            self.preview_server = None

    def stop_electron_preview(self) -> None:
        if self.electron_process is not None and self.electron_process.poll() is None:
            self.electron_process.terminate()
            try:
                self.electron_process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.electron_process.kill()
        self.electron_process = None

    def restart_preview(self) -> None:
        self.stop_electron_preview()
        self.stop_browser_preview()
        if self.preview_mode == "electron":
            self.ensure_electron_preview_started()
            return
        if self.preview_mode == "browser":
            self.ensure_browser_preview_started()
            return

        print("Preview restart skipped: preview_mode is none or terminal.")

    def reset_session_state(self) -> None:
        self.session_done.clear()
        self.completed_lines = []
        self.current_line_id = None
        self.current_line_text = ""
        self.final_text = ""
        self.preview_text = ""
        self.last_output_latency_ms = None

    def compose_transcript(self, include_current: bool) -> str:
        texts = [text for _, text in self.completed_lines if text]
        if include_current and self.current_line_text:
            texts.append(self.current_line_text)
        return "\n".join(texts).strip()

    def update_line_state(self, line_id: int, text: str, is_complete: bool) -> None:
        cleaned = self.clean_text(text).strip()
        with self.status_lock:
            if is_complete:
                for index, (existing_id, _) in enumerate(self.completed_lines):
                    if existing_id == line_id:
                        self.completed_lines[index] = (line_id, cleaned)
                        break
                else:
                    self.completed_lines.append((line_id, cleaned))

                if self.current_line_id == line_id:
                    self.current_line_id = None
                    self.current_line_text = ""
            else:
                self.current_line_id = line_id
                self.current_line_text = cleaned

            self.final_text = self.compose_transcript(include_current=False)
            self.preview_text = self.compose_transcript(include_current=True)

        self.render_preview()

    def start_recording(self) -> None:
        with self.status_lock:
            if self.is_recording:
                print("Already recording.")
                return

        self.ensure_browser_preview_started()
        self.ensure_electron_preview_started()
        self.reset_session_state()
        transcriber = None

        try:
            transcriber = self.create_transcriber()
            transcriber.start()
        except Exception as exc:
            print(f"Moonshine session error: {exc}", file=sys.stderr)
            try:
                if transcriber is not None:
                    transcriber.close()
            except Exception:
                pass
            return

        with self.status_lock:
            self.mic_transcriber = transcriber
            self.is_recording = True

        print(f"Recording started... language={self.language}")

    def stop_recording(self) -> None:
        with self.status_lock:
            if not self.is_recording:
                print("Not recording.")
                return
            self.is_recording = False
            transcriber = self.mic_transcriber
            self.mic_transcriber = None

        print("Recording stopped, finalizing...")

        if transcriber is not None:
            try:
                transcriber.stop()
            except Exception as exc:
                print(f"Moonshine stop error: {exc}", file=sys.stderr)
            finally:
                try:
                    transcriber.close()
                except Exception:
                    pass

        self.clear_preview_line()
        self.commit_final_transcript()
        print(f"Final transcript: {self.final_text.strip()}")
        self.session_done.set()

    def clean_text(self, text: str) -> str:
        return " ".join(text.replace("\u3000", " ").split())

    def commit_final_transcript(self) -> None:
        final_text = self.clean_text(self.final_text).strip()
        if not final_text:
            return

        if self.output_mode == "clipboard":
            pyperclip.copy(final_text)
            self.play_clipboard_notification_sound()

    def play_clipboard_notification_sound(self) -> None:
        sound_sink = os.environ.get("MOONSHINE_SOUND_SINK", "").strip()
        sound_env = os.environ.copy()
        try:
            if sound_sink:
                sound_env["PULSE_SINK"] = sound_sink
            subprocess.Popen(
                CLIPBOARD_NOTIFY_SOUND_CMD,
                env=sound_env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except FileNotFoundError:
            print("cvlc not found; skipped clipboard notification sound", file=sys.stderr)

    def render_preview(self) -> None:
        if self.preview_mode != "terminal":
            return

        preview = self.preview_text.replace("\n", " ").strip()
        if not sys.stdout.isatty():
            return

        shortened = preview[-120:]
        sys.stdout.write(f"\rPreview: {shortened:<120}")
        sys.stdout.flush()

    def clear_preview_line(self) -> None:
        if self.preview_mode == "terminal" and sys.stdout.isatty():
            sys.stdout.write("\r" + (" " * 140) + "\r")
            sys.stdout.flush()

    def get_state_snapshot(self) -> dict[str, Any]:
        with self.status_lock:
            return {
                "running": self.running,
                "is_recording": self.is_recording,
                "preview_text": self.preview_text.strip(),
                "output_mode": self.output_mode,
                "last_output_latency_ms": self.last_output_latency_ms,
                "theme": self.theme,
                "language": self.language,
            }

    def toggle_recording(self) -> None:
        if self.is_recording:
            self.stop_recording()
        else:
            self.start_recording()

    def signal_handler(self, signum: int, frame: Any) -> None:
        if signum == signal.SIGUSR1:
            print("\nReceived toggle signal")
            if not self.is_recording:
                self.start_recording()
            else:
                print("Already recording. Use SIGUSR2 to finalize the current recording.")
        elif signum == signal.SIGUSR2:
            if self.is_recording:
                print("\nReceived finalize signal")
                self.stop_recording()
            else:
                print("\nReceived preview restart signal")
                self.restart_preview()
        elif signum in [signal.SIGINT, signal.SIGTERM]:
            print("\nReceived shutdown signal")
            self.running = False
            if self.is_recording:
                self.stop_recording()
                self.session_done.wait(timeout=10)

    def close(self) -> None:
        self.running = False
        if self.is_recording:
            self.stop_recording()
        self.stop_electron_preview()
        self.stop_browser_preview()

    def run(self) -> None:
        print(
            "Moonshine typing client started. "
            f"Output mode: {self.output_mode}, language: {self.language}"
        )
        print("Waiting for signals...")
        try:
            while self.running:
                time.sleep(1)
        except KeyboardInterrupt:
            self.signal_handler(signal.SIGINT, None)
        finally:
            self.close()


class MoonshineTranscriptListener(TranscriptEventListener):
    def __init__(self, client: MoonshineTypingClient) -> None:
        self.client = client

    def _update_latency(self, event: Any) -> None:
        latency = getattr(event.line, "last_transcription_latency_ms", None)
        if latency is None:
            return
        with self.client.status_lock:
            self.client.last_output_latency_ms = float(latency)

    def on_line_started(self, event: Any) -> None:
        self._update_latency(event)
        self.client.update_line_state(event.line.line_id, event.line.text, is_complete=False)

    def on_line_text_changed(self, event: Any) -> None:
        self._update_latency(event)
        self.client.update_line_state(event.line.line_id, event.line.text, is_complete=False)

    def on_line_completed(self, event: Any) -> None:
        self._update_latency(event)
        self.client.update_line_state(event.line.line_id, event.line.text, is_complete=True)


def resolve_language(
    cli_language: str | None,
    config_language: str | None,
    config_language_hints: Any,
) -> str:
    if cli_language:
        return cli_language

    if isinstance(config_language, str) and config_language in SUPPORTED_LANGUAGES:
        return config_language

    if isinstance(config_language_hints, list):
        for item in config_language_hints:
            if item in SUPPORTED_LANGUAGES:
                return item

    return DEFAULT_LANGUAGE


def load_config(custom_path: str | None = None) -> dict[str, Any]:
    if custom_path:
        config_path = Path(custom_path)
    else:
        config_path = Path.home() / ".config" / DEFAULT_CONFIG_DIR / "config.toml"

    if not config_path.is_file():
        if custom_path:
            print(f"Error: Configuration file not found at {custom_path}")
            raise SystemExit(1)
        return {}

    try:
        with config_path.open("rb") as handle:
            return tomllib.load(handle)
    except tomllib.TOMLDecodeError as exc:
        print(f"Error decoding config file: {exc}")
        return {}
    except OSError as exc:
        print(f"Error reading config file {config_path}: {exc}")
        return {}


def create_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Moonshine voice typing client")
    parser.add_argument("--config", help="Path to a custom TOML configuration file.")
    parser.add_argument(
        "--output-mode",
        choices=["clipboard"],
        help="Output mode",
    )
    parser.add_argument(
        "--sample-rate",
        type=int,
        help=f"PCM sample rate (default: {DEFAULT_SAMPLE_RATE})",
    )
    parser.add_argument(
        "--block-size",
        type=int,
        help=f"Audio block size in frames (default: {DEFAULT_BLOCK_SIZE})",
    )
    parser.add_argument(
        "--language",
        choices=list(SUPPORTED_LANGUAGES),
        help=f"Transcription language (default: {DEFAULT_LANGUAGE})",
    )
    parser.add_argument(
        "--update-interval",
        type=float,
        help=f"Seconds between Moonshine transcript updates (default: {DEFAULT_UPDATE_INTERVAL})",
    )
    parser.add_argument(
        "--preview-mode",
        choices=["none", "terminal", "browser", "electron"],
        help="Preview UI mode",
    )
    parser.add_argument(
        "--theme",
        choices=["light", "dark"],
        help="Preview theme",
    )
    return parser


def validate_settings(settings: dict[str, Any]) -> None:
    if MOONSHINE_IMPORT_ERROR is not None:
        raise ValueError(
            "moonshine-voice is not installed. Run `uv sync` to install dependencies."
        ) from MOONSHINE_IMPORT_ERROR

    if settings["language"] not in SUPPORTED_LANGUAGES:
        raise ValueError(
            f"Unsupported language: {settings['language']}. "
            f"Expected one of {SUPPORTED_LANGUAGES}"
        )

    if settings["sample_rate"] <= 0:
        raise ValueError("sample_rate must be greater than zero")

    if settings["block_size"] <= 0:
        raise ValueError("block_size must be greater than zero")

    if settings["update_interval"] <= 0:
        raise ValueError("update_interval must be greater than zero")


def setup_signal_handlers(client: MoonshineTypingClient) -> None:
    signal.signal(signal.SIGINT, client.signal_handler)
    signal.signal(signal.SIGTERM, client.signal_handler)
    signal.signal(signal.SIGUSR1, client.signal_handler)
    signal.signal(signal.SIGUSR2, client.signal_handler)


def main() -> int:
    parser = create_argument_parser()
    args = parser.parse_args()
    config = load_config(args.config)

    settings = {
        "output_mode": args.output_mode or config.get("output_mode", DEFAULT_OUTPUT_MODE),
        "sample_rate": args.sample_rate or config.get("sample_rate", DEFAULT_SAMPLE_RATE),
        "block_size": args.block_size or config.get("block_size", DEFAULT_BLOCK_SIZE),
        "language": resolve_language(
            args.language,
            config.get("language"),
            config.get("language_hints"),
        ),
        "update_interval": args.update_interval
        or config.get("update_interval", DEFAULT_UPDATE_INTERVAL),
        "preview_mode": args.preview_mode or config.get("preview_mode", DEFAULT_PREVIEW_MODE),
        "theme": args.theme or config.get("theme", DEFAULT_THEME),
    }

    try:
        validate_settings(settings)
        client = MoonshineTypingClient(
            output_mode=settings["output_mode"],
            sample_rate=settings["sample_rate"],
            block_size=settings["block_size"],
            language=settings["language"],
            update_interval=settings["update_interval"],
            preview_mode=settings["preview_mode"],
            theme=settings["theme"],
        )
    except ValueError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 1

    setproctitle(PROCESS_TITLE)
    setup_signal_handlers(client)
    if settings["preview_mode"] == "electron":
        print("Moonshine typing client started with electron preview.")
        client.ensure_electron_preview_started()
    elif settings["preview_mode"] == "browser":
        print("Moonshine typing client started with browser preview.")
        client.ensure_browser_preview_started()
    client.run()
    return 0


class PreviewHttpServer:
    def __init__(self, client: MoonshineTypingClient) -> None:
        self.client = client
        self.host = DEFAULT_BROWSER_PREVIEW_HOST
        self.port = self.find_open_port(DEFAULT_BROWSER_PREVIEW_PORT)
        self.server = self.build_server()
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            name="moonshine-preview-http",
            daemon=True,
        )

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def find_open_port(self, preferred_port: int) -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            if sock.connect_ex((self.host, preferred_port)) != 0:
                return preferred_port
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind((self.host, 0))
            return int(sock.getsockname()[1])

    def build_server(self) -> ThreadingHTTPServer:
        client = self.client
        html = BROWSER_PREVIEW_HTML.encode("utf-8")

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                parsed = urlparse(self.path)
                if parsed.path in ("/", "/index.html"):
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(html)))
                    self.end_headers()
                    self.wfile.write(html)
                    return

                if parsed.path == "/state":
                    payload = json.dumps(
                        client.get_state_snapshot(), ensure_ascii=False
                    ).encode("utf-8")
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return

                self.send_error(HTTPStatus.NOT_FOUND)

            def log_message(self, format: str, *args: Any) -> None:
                return

        return ThreadingHTTPServer((self.host, self.port), Handler)

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


BROWSER_PREVIEW_HTML = """<!doctype html>
<html lang="ja">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Moonshine Preview</title>
  <style>
    :root {
      --bg: #f5f2ef;
      --panel: rgba(248, 244, 241, 0.78);
      --panel-border: rgba(214, 190, 194, 0.54);
      --panel-shadow: 0 18px 38px rgba(77, 53, 56, 0.14);
      --text: #433837;
      --muted: rgba(120, 108, 109, 0.72);
      --recording: #bc6f7a;
      --idle: rgba(120, 108, 109, 0.34);
      --dot: #3c3433;
      --dot-idle: rgba(60, 52, 51, 0.22);
      --button-bg: rgba(255, 255, 255, 0.48);
      --button-border: rgba(164, 142, 146, 0.14);
    }
    body[data-theme="dark"] {
      --bg: #010203;
      --panel: rgba(5, 7, 10, 0.84);
      --panel-border: rgba(255, 255, 255, 0.06);
      --panel-shadow: 0 24px 56px rgba(0, 0, 0, 0.42);
      --text: #f3f6f8;
      --muted: rgba(196, 204, 211, 0.58);
      --recording: #ff9aa9;
      --idle: rgba(196, 204, 211, 0.16);
      --dot: #f2f5f7;
      --dot-idle: rgba(242, 245, 247, 0.14);
      --button-bg: rgba(255, 255, 255, 0.05);
      --button-border: rgba(255, 255, 255, 0.06);
    }
    * { box-sizing: border-box; }
    html, body {
      margin: 0;
      min-height: 100%;
      font-family: "SF Pro Display", "Noto Sans", "Segoe UI", sans-serif;
      color: var(--text);
      background: var(--bg);
    }
    body {
      min-height: 100vh;
      display: grid;
      place-items: center;
      padding: 20px;
      background:
        radial-gradient(circle at top, rgba(255,255,255,0.92), rgba(243,240,237,0.98) 46%, rgba(235,231,228,1)),
        linear-gradient(180deg, rgba(255,255,255,0.6), rgba(233,228,225,0.92));
    }
    body[data-theme="dark"] {
      background:
        radial-gradient(circle at top, rgba(34, 40, 46, 0.28), rgba(4, 5, 8, 0.96) 44%, rgba(1, 2, 3, 1)),
        linear-gradient(180deg, rgba(8, 10, 13, 0.94), rgba(2, 3, 5, 0.98));
    }
    body.overlay {
      background: transparent;
      padding: 0;
      display: block;
      overflow: hidden;
    }
    .shell {
      width: min(680px, 92vw);
      min-height: 92px;
      border-radius: 0;
      padding: 10px 15px 8px;
      background: var(--panel);
      border: 1px solid var(--panel-border);
      backdrop-filter: blur(40px) saturate(1.18);
      -webkit-backdrop-filter: blur(40px) saturate(1.18);
      box-shadow: var(--panel-shadow);
      position: relative;
      overflow: hidden;
    }
    body.overlay .shell {
      width: 100%;
      margin: 0;
      -webkit-app-region: drag;
    }
    .shell::before {
      content: "";
      position: absolute;
      inset: 0;
      background:
        linear-gradient(180deg, rgba(255,255,255,0.24), rgba(255,255,255,0)),
        radial-gradient(circle at top left, rgba(255,255,255,0.12), transparent 38%);
      pointer-events: none;
    }
    body[data-theme="dark"] .shell::before {
      background:
        linear-gradient(180deg, rgba(255,255,255,0.08), rgba(255,255,255,0)),
        radial-gradient(circle at top left, rgba(255,255,255,0.04), transparent 36%);
    }
    .topline {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      margin-bottom: 0;
      position: relative;
      z-index: 1;
    }
    .status-cluster {
      display: inline-flex;
      align-items: center;
      gap: 8px;
      min-width: 0;
    }
    .status-dot {
      width: 10px;
      height: 10px;
      border-radius: 999px;
      background: var(--idle);
      box-shadow: 0 0 0 rgba(169, 92, 102, 0);
      transition: all 180ms ease;
      flex: 0 0 auto;
    }
    body[data-recording="true"] .status-dot {
      background: var(--recording);
      box-shadow: 0 0 0 5px rgba(188, 111, 122, 0.14);
    }
    .status-text {
      font-size: 10px;
      font-weight: 700;
      letter-spacing: 0.14em;
      color: var(--muted);
      text-transform: uppercase;
      white-space: nowrap;
    }
    .meta {
      font-size: 10px;
      color: rgba(120, 108, 109, 0.56);
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
      min-width: 0;
      flex: 1;
      text-align: right;
    }
    .overlay-controls {
      display: flex;
      align-items: center;
      gap: 5px;
      opacity: 0;
      transition: opacity 160ms ease;
      -webkit-app-region: no-drag;
    }
    body.overlay:hover .overlay-controls,
    body:not(.overlay) .overlay-controls {
      opacity: 1;
    }
    .overlay-controls button {
      border: 1px solid var(--button-border);
      background: rgba(255, 255, 255, 0.34);
      color: rgba(67, 56, 55, 0.46);
      border-radius: 999px;
      padding: 4px 9px;
      font-size: 10px;
      font-weight: 600;
      cursor: pointer;
      backdrop-filter: blur(16px);
    }
    .overlay-controls button:hover {
      background: rgba(255,255,255,0.72);
      color: rgba(67, 56, 55, 0.78);
    }
    body[data-theme="dark"] .overlay-controls button {
      background: rgba(255,255,255,0.05);
      color: rgba(243, 246, 248, 0.56);
    }
    body[data-theme="dark"] .overlay-controls button:hover {
      background: rgba(255,255,255,0.12);
      color: rgba(243, 246, 248, 0.92);
    }
    .preview-wrap {
      position: relative;
      z-index: 1;
      padding-top: 8px;
      display: flex;
      flex-direction: column;
      justify-content: center;
    }
    .preview {
      min-height: 40px;
      max-height: 40px;
      overflow-y: auto;
      overflow-x: hidden;
      font-size: 16px;
      line-height: 1.28;
      font-weight: 700;
      letter-spacing: 0;
      color: var(--text);
      scrollbar-width: none;
    }
    .preview::-webkit-scrollbar { display: none; }
    .placeholder {
      color: rgba(94, 81, 80, 0.44);
      font-weight: 500;
    }
    .meter {
      position: relative;
      z-index: 1;
      display: grid;
      grid-template-columns: repeat(20, minmax(0, 1fr));
      gap: 5px;
      margin-top: 10px;
      align-items: end;
      width: 76%;
      margin-left: auto;
      margin-right: auto;
    }
    .meter-dot {
      height: 5px;
      border-radius: 999px;
      background: var(--dot-idle);
      transform-origin: center;
      transition: transform 140ms ease, background 140ms ease, opacity 140ms ease;
      opacity: 0.6;
    }
    body[data-recording="true"] .meter-dot {
      background: var(--dot);
      animation: bob 0.95s ease-in-out infinite;
      opacity: 1;
    }
    body[data-recording="true"] .meter-dot:nth-child(4n) { animation-duration: 0.82s; }
    body[data-recording="true"] .meter-dot:nth-child(5n) { animation-duration: 1.18s; }
    body[data-recording="true"] .meter-dot:nth-child(3n) { animation-delay: -0.24s; }
    @keyframes bob {
      0%, 100% { transform: scaleY(0.55); }
      25% { transform: scaleY(1.75); }
      50% { transform: scaleY(2.35); }
      75% { transform: scaleY(1.25); }
    }
    @media (max-width: 560px) {
      .shell {
        width: min(94vw, 460px);
        border-radius: 0;
        padding: 10px 14px 8px;
      }
      .meter {
        width: 82%;
      }
      .preview {
        font-size: 16px;
        min-height: 40px;
        max-height: 40px;
      }
      .meta {
        display: none;
      }
    }
  </style>
</head>
<body>
  <main class="shell">
    <section class="topline">
      <div class="status-cluster">
        <div id="status-dot" class="status-dot"></div>
        <div id="status-text" class="status-text">Idle</div>
      </div>
      <div id="meta" class="meta">Clipboard ready</div>
      <section class="overlay-controls" id="overlay-controls" hidden>
        <button type="button" id="minimize">Hide</button>
        <button type="button" id="close">Close</button>
      </section>
    </section>
    <section class="preview-wrap">
      <div id="preview" class="preview placeholder">Listening…</div>
      <div class="meter" aria-hidden="true">
        <span class="meter-dot"></span><span class="meter-dot"></span><span class="meter-dot"></span><span class="meter-dot"></span>
        <span class="meter-dot"></span><span class="meter-dot"></span><span class="meter-dot"></span><span class="meter-dot"></span>
        <span class="meter-dot"></span><span class="meter-dot"></span><span class="meter-dot"></span><span class="meter-dot"></span>
        <span class="meter-dot"></span><span class="meter-dot"></span><span class="meter-dot"></span><span class="meter-dot"></span>
        <span class="meter-dot"></span><span class="meter-dot"></span><span class="meter-dot"></span><span class="meter-dot"></span>
      </div>
    </section>
  </main>
  <script>
    const body = document.body;
    const statusTextEl = document.getElementById("status-text");
    const metaEl = document.getElementById("meta");
    const previewEl = document.getElementById("preview");
    const overlayControlsEl = document.getElementById("overlay-controls");
    const params = new URLSearchParams(window.location.search);
    const isOverlay = params.get("mode") === "electron";

    if (isOverlay) {
      body.classList.add("overlay");
      overlayControlsEl.hidden = false;
      document.getElementById("minimize").addEventListener("click", () => {
        window.moonshineDesktop?.minimizeWindow?.();
      });
      document.getElementById("close").addEventListener("click", () => {
        window.moonshineDesktop?.closeWindow?.();
      });
    }

    function setText(el, value, fallback) {
      const text = value && value.trim() ? value : fallback;
      el.textContent = text;
      el.classList.toggle("placeholder", text === fallback);
    }

    async function refresh() {
      try {
        const response = await fetch("/state", { cache: "no-store" });
        const state = await response.json();
        const isRecording = Boolean(state.is_recording);
        body.dataset.theme = state.theme || "light";
        body.dataset.recording = isRecording ? "true" : "false";
        statusTextEl.textContent = isRecording ? "Recording" : "Idle";
        metaEl.textContent = isRecording
          ? "Live preview · " + (state.last_output_latency_ms == null ? "typing -" : "typing " + Math.round(state.last_output_latency_ms) + " ms")
          : "Clipboard ready";
        setText(previewEl, state.preview_text, "Listening…");
        previewEl.scrollTop = previewEl.scrollHeight;
      } catch (error) {
        body.dataset.recording = "false";
        statusTextEl.textContent = "Offline";
        metaEl.textContent = "Preview server disconnected";
      } finally {
        window.setTimeout(refresh, 120);
      }
    }
    refresh();
  </script>
</body>
</html>
"""


if __name__ == "__main__":
    raise SystemExit(main())

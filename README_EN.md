<h1 align="center">moonshine-typing</h1>

<p align="center">
  Linux voice typing client powered by Moonshine
</p>

<p align="center">
  <a href="README.md"><img src="https://img.shields.io/badge/ドキュメント-日本語-white.svg" alt="JA doc"></a>
  <a href="README_EN.md"><img src="https://img.shields.io/badge/english-document-white.svg" alt="EN doc"></a>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/Linux-Ubuntu%20Desktop-E95420?logo=ubuntu&logoColor=white" alt="Linux Ubuntu Desktop">
  <img src="https://img.shields.io/badge/Preview-Electron%20%2F%20Browser-47848F?logo=electron&logoColor=white" alt="Electron or Browser Preview">
  <img src="https://img.shields.io/badge/STT-Moonshine-111111" alt="Moonshine">
</p>

`moonshine-typing` is a Linux voice typing client built on Moonshine.  
Interim transcript is shown in an Electron overlay, and the final transcript is copied to the clipboard by default.

## Features

- Local speech recognition with Moonshine
- Start recording with `SIGUSR1`
- Finalize recording with `SIGUSR2`, or reopen preview when idle
- Electron overlay preview
- Clipboard output

## Requirements

- Python 3.11+
- `uv`
- Linux desktop
- A microphone input environment with PortAudio available
- If you want the Electron preview:
  - `npm`
  - `npm install` inside `electron_preview`
- If you want clipboard output:
  - `wl-copy`, `xclip`, or `xsel` available for `pyperclip`
- If you want a notification sound:
  - `cvlc`
  - `MOONSHINE_SOUND_SINK` is optional if you want to force the output sink

## Quick Start

```bash
uv sync
npm --prefix electron_preview install
uv run client.py
```

Moonshine model download happens when recording starts for the first time. The default language is `ja`.
Models are stored in `~/.cache/moonshine_voice` by default, and you can override the location with the `MOONSHINE_VOICE_CACHE` environment variable.

## Run

```bash
uv run client.py
```

Defaults:

- `output_mode = "clipboard"`
- `preview_mode = "electron"`
- `language = "ja"`
- `sample_rate = 16000`
- `block_size = 1024`

## CLI examples

```bash
uv run client.py
uv run client.py --language ja --preview-mode browser
uv run client.py --language en --preview-mode terminal
uv run client.py --preview-mode none
uv run client.py --theme dark
```

## Signals

```bash
systemctl --user kill -s SIGUSR1 moonshine-typing-client.service
systemctl --user kill -s SIGUSR2 moonshine-typing-client.service
systemctl --user kill -s SIGTERM moonshine-typing-client.service
```

- `SIGUSR1`: starts recording
- `SIGUSR2`: finalizes the current recording, or reopens the preview when idle
- `SIGTERM`: exits the client

When running directly instead of via systemd:

```bash
pkill -f -SIGUSR1 moonshine-typing-client
pkill -f -SIGUSR2 moonshine-typing-client
pkill -f -SIGTERM moonshine-typing-client
```

## Config

By default, the client reads `~/.config/moonshine-typing/config.toml`.

```toml
sample_rate = 16000
block_size = 1024
language = "ja"
update_interval = 0.25
output_mode = "clipboard"
preview_mode = "electron"
theme = "light"
```

If an older config still contains `language_hints = ["ja", "en"]`, the first supported language is used.

## Preview Modes

- `electron`: transparent overlay preview
- `browser`: local HTTP preview
- `terminal`: terminal preview
- `none`: no preview

## systemd

A service example is available at [`systemd/moonshine-typing-client.service`](systemd/moonshine-typing-client.service).

```bash
mkdir -p ~/.config/systemd/user ~/.config/moonshine-typing
cp systemd/moonshine-typing-client.service ~/.config/systemd/user/
cp systemd/moonshine.env.example ~/.config/moonshine-typing/moonshine.env
systemctl --user import-environment DISPLAY WAYLAND_DISPLAY XDG_RUNTIME_DIR DBUS_SESSION_BUS_ADDRESS
systemctl --user daemon-reload
systemctl --user enable --now moonshine-typing-client.service
```

Check status:

```bash
systemctl --user status moonshine-typing-client.service
journalctl --user -u moonshine-typing-client.service -f
```

<h1 align="center">moonshine-typing</h1>

<p align="center">
  Moonshine を使った Linux 向け音声入力クライアント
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

Moonshine を使った Linux 向け音声入力クライアントです。  
録音中の途中経過は Electron overlay で表示し、確定したテキストはデフォルトで clipboard に反映します。

## ✨ Features

- Moonshine によるローカル音声認識
- `SIGUSR1` で録音開始
- `SIGUSR2` で録音確定、待機中は preview 再表示
- Electron overlay preview
- clipboard 出力

## ✅ Requirements

- Python 3.11+
- `uv`
- Linux desktop
- PortAudio が利用できるマイク入力環境
- preview に Electron を使う場合:
  - `npm`
  - `electron_preview` での `npm install`
- `clipboard` 出力を使う場合:
  - `wl-copy` / `xclip` / `xsel` のいずれかを `pyperclip` が使える状態
- 通知音を鳴らす場合:
  - `cvlc`
  - `MOONSHINE_SOUND_SINK` は通知音の出力先を固定したい場合のみ任意で指定

## 🚀 Quick Start

```bash
uv sync
npm --prefix electron_preview install
uv run client.py
```

初回の録音開始時に Moonshine のモデル取得が走ります。デフォルト言語は `ja` です。
モデルはデフォルトで `~/.cache/moonshine_voice` に保存され、`MOONSHINE_VOICE_CACHE` 環境変数で保存先を上書きできます。

Electron preview を使わない場合は、追加インストールなしで `--preview-mode browser|terminal|none` を使えます。

## ▶️ Run

```bash
uv run client.py
```

デフォルトは次です。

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

## 📡 Signals

```bash
systemctl --user kill -s SIGUSR1 moonshine-typing-client.service
systemctl --user kill -s SIGUSR2 moonshine-typing-client.service
systemctl --user kill -s SIGTERM moonshine-typing-client.service
```

- `SIGUSR1`: 録音を開始します
- `SIGUSR2`: 録音中なら停止してテキストを確定し、待機中なら preview window を再生成します
- `SIGTERM`: クライアントを終了します

service を使わず直接起動している場合は `pkill -f` でも送れます。

```bash
pkill -f -SIGUSR1 moonshine-typing-client
pkill -f -SIGUSR2 moonshine-typing-client
pkill -f -SIGTERM moonshine-typing-client
```

## ⚙️ Config

デフォルトで `~/.config/moonshine-typing/config.toml` を読みます。

```toml
sample_rate = 16000
block_size = 1024
language = "ja"
update_interval = 0.25
output_mode = "clipboard"
preview_mode = "electron"
theme = "light"
```

旧設定の `language_hints = ["ja", "en"]` が残っている場合は、先頭の対応言語を使います。

## 🖥️ Preview Modes

- `electron`: 透明 overlay preview
- `browser`: ローカル HTTP preview
- `terminal`: ターミナル表示
- `none`: preview なし

## 🧩 systemd

service 例は [`systemd/moonshine-typing-client.service`](systemd/moonshine-typing-client.service) にあります。  
配置先の repo パスに合わせて `WorkingDirectory` は調整してください。

```bash
mkdir -p ~/.config/systemd/user ~/.config/moonshine-typing
cp systemd/moonshine-typing-client.service ~/.config/systemd/user/
cp systemd/moonshine.env.example ~/.config/moonshine-typing/moonshine.env
systemctl --user import-environment DISPLAY WAYLAND_DISPLAY XDG_RUNTIME_DIR DBUS_SESSION_BUS_ADDRESS
systemctl --user daemon-reload
systemctl --user enable --now moonshine-typing-client.service
```

確認:

```bash
systemctl --user status moonshine-typing-client.service
journalctl --user -u moonshine-typing-client.service -f
```

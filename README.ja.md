[English](README.md) | [日本語](README.ja.md) | [한국어](README.ko.md)

# juart-cli

Intel/Altera Quartus FPGA 環境向けの対話型 JTAG UART ターミナルです。即時送信（`direct`）と行編集後の送信（`buffer`）、厳密なバイナリ HEX 送信、安全なシェル切り替え、およびオプトイン形式の JSONL セッションログ記録を備えています。

## 主な機能

- **2 つの送信モード**
  - `[direct]`（初期モード）: 印字可能な ASCII 文字をキー入力と同時に送信します（`Enter` は `0x0D`、`Tab` は `0x09`、`Backspace` は `0x08`、`Ctrl+D` は `0x04`）。ローカル TX エコーは無効です。
  - `[buffer]`: 最大 4096 バイトの ASCII/Tab 入力をローカルで編集してから送信します。`Enter` は編集済みバイト**のみ**を送信し、暗黙の CR/LF は付与しません。空バッファかつアイドル時の `Enter` は何も送信しません。
- **厳密なバイナリ送信と安全な受信表示**
  - `:hex <pairs>` により、改行コードを自動付加せず任意のバイナリ列（1〜4096 バイト）を送信できます。
  - `:view text`（制御文字を `\xNN` としてエスケープし、端末エスケープシーケンス注入を防止）と `:view hex` を切り替えられます。
- **サブプロセス分離された Quartus バックエンド**
  - ベンダーのネイティブライブラリ（`jtag_client` / `jtag_atlantic`）は UI プロセスに一切ロードしません。
  - すべてのベンダー I/O はタイムアウト付きの独立ワーカープロセスで実行され、ハング時はプロセスを確実に終了・回収します。また、ベンダー側が受理したバイト数と flush 完了を分離して記録します。
- **安全な外部コマンド・シェル連携**
  - `:d`（`:disconnect`）で JTAG UART の占有を解放しつつ、CLI と未送信バッファを保持したまま待機できます。
  - 切断状態（`DISCONNECTED`）でのみ `:! [command]` から外部コマンド（FPGA プログラマ等）や対話シェルを実行でき、終了後は元の編集状態に戻って `:c`（`:connect`）で再接続できます。
- **オプトインの構造化 JSONL ログ**
  - `:log start <path>` / `:log stop` により、受理済み TX・生 RX バイト列・状態遷移・送信結果を新規 JSONL ファイルへ記録します。
  - ディスク I/O は有界キューを持つ専用ワーカープロセスに分離されており、ファイル障害やキュー溢れが起きても UART セッション自体は継続できます。
- **正確な配送アカウンティング**
  - 0 バイト受理が確定した失敗では、明示的に再試行できるようテキストバッファを保持します。
  - 部分受理または配送不確定の失敗では、重複送信を防ぐため自動再送を行わず、エディタをクリアしたうえで受理バイト数と復元用スナップショットを表示します。

## 動作要件

- **Python**: 3.12 以上（64-bit）
- **パッケージマネージャ**: [`uv`](https://docs.astral.sh/uv/)（推奨）または標準の `pip` + `venv`
- **ベンダー環境**: Python ランタイムのアーキテクチャと一致する Intel/Altera Quartus（または Quartus Programmer）
  - ネイティブ Windows x64 Python + Quartus `bin64`（`jtag_client.dll`, `jtag_atlantic.dll`, `jtagconfig.exe`）
  - Linux x64 Python + Quartus `linux64`（`libjtag_client.so`, `libjtag_atlantic.so`, `jtagconfig`）
- **ハードウェア**: ケーブル対応 OS ドライバ、稼働中の JTAG サーバー、および JTAG UART 回路が書き込み済みの FPGA
  - `juart-cli` はベンダーライブラリ・OS ドライバ・ビットストリームを同梱せず、FPGA の書き込みやリセットも自動では行いません。

## クイックスタート

### `uv` でインストール（推奨）

```bash
uv sync --dev
uv run juart --help
```

### `pip` でインストール（`uv` を使わない場合）

```powershell
# PowerShell (Windows)
python -m venv .venv
.venv\Scripts\python.exe -m pip install -e .
.venv\Scripts\juart.exe --help
```

```bash
# Linux (bash)
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/juart --help
```

> `pip` 環境では、`uv run juart` の代わりに `.venv\Scripts\juart.exe`（または仮想環境有効化後の `juart` / `python -m juart`）を使用してください。

### 実機への接続

Quartus のインストール先を指定し、接続前にドライバとケーブルを確認します。

```powershell
# PowerShell (Windows) — 実際の Quartus インストールパスに置き換えてください
$env:QUARTUS_ROOTDIR = 'C:\altera_lite\25.1std\quartus'
uv run juart --list-drivers
uv run juart --list-cables

# 対話ターミナルを起動（対象が一意であれば自動接続）
uv run juart --quartus-root $env:QUARTUS_ROOTDIR
```

```bash
# Cygwin (Bash / Mintty) — ネイティブ Windows Python の仮想環境を使い、:! に Cygwin Bash を指定
export QUARTUS_ROOTDIR='C:\altera_lite\25.1std\quartus'
/cygdrive/c/path/to/juart-cli/.venv/Scripts/python.exe -m juart --shell "$(cygpath -w /bin/bash)"
```

```bash
# Linux (bash) — 実際の Quartus インストールパスに置き換えてください
export QUARTUS_ROOTDIR=/opt/intelFPGA/quartus
uv run juart --list-drivers
uv run juart --list-cables

# ケーブル・デバイス・UART インスタンスを明示して起動
uv run juart --cable "USB-Blaster [USB-0]" --device 1 --instance 0
```

CLI は `juart` コマンドまたは `python -m juart` のどちらからでも起動できます。CMD、Git Bash、Cygwin の `PATH` 設定、WSL の詳細は[運用ランブック・ユーザーガイド](docs/user-guide.ja.md)を参照してください。

## CLI オプション

| オプション | 説明 |
| --- | --- |
| `--version` | バージョンを表示して終了します。 |
| `--driver {quartus}` | トランスポートドライバを選択します（デフォルト: `quartus`）。 |
| `--list-drivers` | `--quartus-root` / `QUARTUS_ROOTDIR` に Quartus x64 ファイルが存在するか確認します。 |
| `--list-cables` | `jtagconfig --listhardware` 経由でローカル JTAG ケーブルを一覧表示します。 |
| `--cable CABLE` | `--list-cables` で表示された正確なケーブル識別子。 |
| `--device N` | JTAG チェーン上の 1 始まりのデバイス番号。 |
| `--instance N` | JTAG UART インスタンス番号（`0`〜`255`）。 |
| `--quartus-root PATH` | Quartus インストールディレクトリ（`QUARTUS_ROOTDIR` より優先）。 |
| `--shell PATH` | `:!` で使用するシェル実行ファイル（`cmd`, `powershell`, `pwsh`, `sh`, `bash`, `zsh`, `dash`, `ksh`, `fish`）。 |

> `--list-drivers` と `--list-cables` は排他指定であり、非対話モードで実行されます。対話セッションの起動には TTY が必要です。

## 対話コマンドとキー操作

どちらの送信モードでも `:` を押すとコマンド入力に入ります（リテラルのコロンは `::` で送信・挿入します）。

| コマンド / キー | 動作 |
| --- | --- |
| `:direct`, `:buffer` | 送信モードを切り替え（`direct` へ戻る前に未送信バッファを送信またはクリアする必要があります）。 |
| `:c` / `:connect` | 指定ターゲットの JTAG UART に接続します。 |
| `:d` / `:disconnect` | CLI と未送信バッファを保持したまま JTAG UART リソースを解放します。 |
| `:r` / `:reconnect` | 切断してから再接続します。 |
| `:s` / `:status` | 接続状態、モード、未送信バイト数、表示形式、ログ、シェル、直近エラーを表示します。 |
| `:i` / `:info` | ドライバ、確定ターゲット（`cable`, `device`, `instance`）、状態、ワーカー情報を表示します。 |
| `:h` / `:help` | ターミナル内でヘルプを表示します。 |
| `:q` / `:quit`, `Ctrl+C` | リソースを解放し、記録中のログをフラッシュ・終了して抜けます。 |
| `:hex <pairs>` | 空白区切り 2 桁 HEX（1〜4096 バイト）を厳密送信（空バッファかつアイドル接続時のみ）。 |
| `:view text\|hex` | 受信表示をエスケープ済みテキストと大文字 HEX 表示の間で切り替えます。 |
| `:log start <path>` | 新規 JSONL ログファイルを排他作成して記録開始（空白を含むパスは引用符で囲みます）。 |
| `:log stop` | 記録中の JSONL ログをフラッシュして閉じます。 |
| `:! [command]` | 外部コマンドを実行、または対話シェルを起動（事前に `:d` で `DISCONNECTED` 状態にする必要があります）。 |
| `::` | リテラルの `:` を送信（`direct`）または挿入（`buffer`）します。 |
| `Esc` | コマンド入力のキャンセル、または `buffer` モード中の未送信入力をクリアします。 |
| `Tab`, `Up` / `Down` | コマンド補完とセッション内コマンド履歴の参照（コマンド入力時）。 |

## 開発とテスト

```bash
# ハードウェア非依存の単体・結合テストを実行
uv run pytest

# Ruff でリントを実行
uv run ruff check .

# wheel および sdist をビルド
uv build
```

[`tests/test_hardware.py`](tests/test_hardware.py) の実機受け入れテストはデフォルトではスキップされます。バイトエコー（ループバック）動作を行う任意の JTAG UART デザインを書き込んだ実機に対して実行する場合のみ、`JUART_RUN_HARDWARE=1` を明示してください。`juart-cli` 本体は、標準の Intel/Altera JTAG UART IP を備えた任意の FPGA デザインで利用できます。

## ドキュメント

- **ユーザーガイド / 運用ランブック**
  - [English (`docs/user-guide.en.md`)](docs/user-guide.en.md)
  - [日本語 (`docs/user-guide.ja.md`)](docs/user-guide.ja.md)
  - [한국어 (`docs/user-guide.ko.md`)](docs/user-guide.ko.md)

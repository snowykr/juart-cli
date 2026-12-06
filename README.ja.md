[English](https://github.com/snowykr/juart-cli/blob/main/README.md) | [日本語](https://github.com/snowykr/juart-cli/blob/main/README.ja.md) | [한국어](https://github.com/snowykr/juart-cli/blob/main/README.ko.md)

# juart-cli

`juart` は Intel/Altera FPGA 向けの対話型 JTAG UART ターミナルです。インシステムメモリを読み書きするコマンドも備えています。

## 対応プラットフォーム

| OS | インストールするもの | ケーブルとドライバ |
| --- | --- | --- |
| Windows x64 | Quartus またはスタンドアロン版 Quartus Programmer と、ケーブルの OS ドライバ | Quartus の `jtagconfig` に表示されるケーブル。`quartus` ドライバ |
| Linux x64 | Quartus またはスタンドアロン版 Quartus Programmer。JTAG サーバーがケーブルを使える権限も必要 | Quartus の `jtagconfig` に表示されるケーブル。`quartus` ドライバ |
| macOS arm64 / x86_64 | Homebrew の `libftdi` と `libusb`。Quartus は不要 | USB-Blaster（USB ID `09fb:6001`〜`09fb:6003`）。内蔵の `macos` ドライバ |

どのプラットフォームでも、64 ビットの Python 3.12 以降と、JTAG UART を含むデザインを書き込み済みの FPGA が必要です。対応構成とテスト済み構成は[ユーザーガイド](https://github.com/snowykr/juart-cli/blob/main/docs/user-guide.ja.md)の 7 章にまとめています。

## インストール

```bash
uv tool install juart-cli
```

pip を使う場合は、仮想環境の中で `python -m pip install juart-cli` を実行します。

macOS では、先に 2 つのライブラリを入れてから、リポジトリから `juart` をインストールします。

```bash
brew install libftdi libusb
uv tool install git+https://github.com/snowykr/juart-cli
```

macOS ドライバと同梱サンプルは、0.2.0 の次のリリースに入ります。それまではリポジトリからインストールしてください。同じ `git+https` コマンドは Windows と Linux でも使えます。

## はじめてのセッション

先に、JTAG UART を含むデザインをボードに書き込んでおきます。受信したバイトをそのまま返すデザインを、後述の「同梱サンプル」で用意しています。

Windows（PowerShell）:

```powershell
# Quartus のインストール先を juart に伝える
$env:QUARTUS_ROOTDIR = 'C:\altera_lite\25.1std\quartus'
juart --list-cables
juart
```

Linux:

```bash
# Quartus のインストール先を juart に伝える
export QUARTUS_ROOTDIR=/opt/intelFPGA/quartus
juart --list-cables
juart
```

macOS:

```bash
juart --list-cables
juart
```

`--list-cables` はケーブルの識別子を 1 行に 1 つずつ表示します。ケーブル、FPGA、JTAG UART がそれぞれ 1 つだけなら、`juart` は起動と同時に接続し、ステータス行が `[connected] [direct] [TRANSMIT] [pending 0 bytes] [log off] [view text]` になります。複数ある場合は `--cable`、`--device`、`--instance` でターゲットを指定します。

| 入力 | 結果 |
| --- | --- |
| `a` | `juart` がそのバイトをすぐに送信します。エコーデザインが同じバイトを返し、`[RX] a` と表示されます。 |
| `:h` | コマンドとキー操作の一覧を表示します。 |
| `:d` | JTAG UART を解放し、ステータス行が `[disconnected]` になります。`:c` で再接続します。 |
| `:q` | 切断して終了します。 |

## コマンド

`:` を押すとコマンド行が開きます。`Tab` でコマンド名を補完し、`Up` と `Down` で以前のコマンドを呼び出し、`Esc` で取り消します。

| コマンド | 動作 |
| --- | --- |
| `:c` / `:connect` | 選択した JTAG UART に接続します。 |
| `:d` / `:disconnect` | JTAG UART を解放します。`juart` は開いたままで、未送信の入力も残ります。 |
| `:r` / `:reconnect` | 切断してから接続し直します。 |
| `:s` / `:status` | 接続状態、モード、未送信バイト数、表示形式、ログ、シェル、直近のエラーを表示します。 |
| `:i` / `:info` | ドライバ、ケーブル、デバイス、インスタンス、ワーカーの情報を表示します。 |
| `:h` / `:help` | コマンドとキー操作の一覧を表示します。 |
| `:q` / `:quit` | 切断して終了します。`Ctrl+C` も同じ動作で、メモリコマンドの実行中はそのコマンドを中止します。 |
| `:direct` | キーを押すたびにすぐ送信します（起動時のモード）。`Enter` は `0x0D`、`Tab` は `0x09`、`Backspace` は `0x08`、`Ctrl+D` は `0x04` を送ります。 |
| `:buffer` | 最大 4096 バイトの 1 行を編集します。`Enter` は編集したバイトだけを送り、CR や LF は付けません。 |
| `:hex <pairs>` | 2 桁の 16 進数で書いた 1〜4096 バイトを送信します。例: `:hex 61 62 0d` |
| `:view text\|hex` | 受信バイトをテキストで表示するか、16 進数で表示するかを切り替えます。 |
| `:mset <instance> <file>` / `:memeset` | `.mif` または `.hex` ファイルをメモリインスタンスに書き込みます。 |
| `:mget <instance> <file>` / `:memget` | メモリインスタンスを新しい `.mif` または `.hex` ファイルに読み出します。 |
| `:log start <path>`, `:log stop` | セッションを新しい JSONL ファイルに記録します。 |
| `:! [command]` | 切断中にシェルコマンドを実行するか、シェルを開きます。 |
| `::` | `:` そのものを送信します（`buffer` モードでは挿入します）。 |

## メモリの読み書き

```text
:mget DMEM before.mif
:mset DMEM update.mif
```

`DMEM` は、同梱の `echo_memory` デザインが持つ 256 ワード・32 ビットのメモリインスタンスです。`:mget` はインスタンスを新しいファイルに読み出し、既存のファイルは指定できません。`:mset` はファイルをインスタンスに書き込みます。転送の間、`juart` は JTAG UART を解放し、終わると接続し直します。Windows と Linux では Quartus の `quartus_stp` が転送し、macOS ではドライバ自身が転送します。メモリコマンドは、ケーブルが 1 本で、そこに FPGA が 1 個つながっている構成で使えます。ファイルの規則と上限は[ユーザーガイド](https://github.com/snowykr/juart-cli/blob/main/docs/user-guide.ja.md)の 5.4 節にあります。

## シェル連携とログ

```text
:d
:! quartus_pgm -c "USB-Blaster [USB-0]" -m JTAG -o "p;design.sof"
:c
```

`:!` は `juart` の切断中にシェルでコマンドを実行するので、その間は別のツールがケーブルを使えます。未送信の入力はそのまま残り、`:c` でセッションに戻ります。

```text
:log start run-01.jsonl
:log stop
```

ログには、送信バイト、受信バイト、接続状態の変化が 1 行 1 件の JSON レコードとして残ります。`:log start` は新しいファイルを作成し、既存のファイルは指定できません。

## 同梱サンプル

```bash
juart --copy-examples juart-examples
cd juart-examples/fpga
quartus_sh -t build.tcl echo
quartus_pgm -c "USB-Blaster [USB-0]" -m JTAG -o "p;build/echo/output_files/echo.sof"
```

`--copy-examples` は、2 つの FPGA デザインとメモリ用スクリプトを新しいディレクトリにコピーします。`echo` は受信したバイトをすべてそのまま返します。`echo_memory` はそれに `DMEM` メモリインスタンスを加えたもので、`build.tcl echo_memory` でビルドします。どちらも DE0-CV ボード（Cyclone V 5CEBA4F23C7）向けで、ビルドには Cyclone V に対応した Quartus が必要です。ビルド結果は `build/<design>/output_files/<design>.sof` に出力されます。

`juart` は FPGA に書き込みません。`.sof` の書き込みには Windows または Linux の Quartus Programmer（`quartus_pgm`）を使い、書き込んだデザインはボードの電源が切れるまで保持されます。どちらのデザインも、バイト `0x04`（`direct` モードの `Ctrl+D`）を受け取ると、`KEY[1]` を押すまでエコーを止めます。

## オプション

| オプション | 説明 |
| --- | --- |
| `--list-cables` | ドライバが見つけたケーブルを 1 行に 1 つずつ表示して終了します。 |
| `--list-drivers` | 各ドライバに必要なファイルがあるかどうかを表示して終了します。 |
| `--cable CABLE` | ケーブルの識別子。`--list-cables` の表示どおりに指定します。 |
| `--device DEVICE` | JTAG チェーン内での FPGA の位置。1 から数えます。 |
| `--instance INSTANCE` | JTAG UART のインスタンス番号。0〜255。 |
| `--driver {auto,quartus,macos}` | ドライバ。既定の `auto` は、macOS では `macos`、Windows と Linux では `quartus` を選びます。 |
| `--quartus-root QUARTUS_ROOT` | Windows と Linux での Quartus のインストール先。`QUARTUS_ROOTDIR` より優先されます。 |
| `--shell SHELL` | `:!` で使うシェル。既定は Windows では `COMSPEC`、それ以外では `SHELL` です。 |
| `--hdl-dir HDL_DIR` | 自作の `memset.tcl` と `memget.tcl` を置いたディレクトリ。既定は同梱のスクリプトです。 |
| `--copy-examples DIRECTORY` | 同梱のスクリプトと FPGA ソースを新しいディレクトリにコピーして終了します。 |
| `--version`, `--help` | バージョンまたはオプション一覧を表示して終了します。 |

## ドキュメント

- ユーザーガイド: [English](https://github.com/snowykr/juart-cli/blob/main/docs/user-guide.en.md) | [日本語](https://github.com/snowykr/juart-cli/blob/main/docs/user-guide.ja.md) | [한국어](https://github.com/snowykr/juart-cli/blob/main/docs/user-guide.ko.md)
- メンテナー向けのリリース手順: [RELEASING.md](https://github.com/snowykr/juart-cli/blob/main/RELEASING.md)

## 開発

```bash
uv sync
uv run ruff check src tests
uv run pytest
```

テストスイートと、明示的に有効にするハードウェアテストについては、ユーザーガイドの 8 章で説明しています。

## サードパーティのライセンス表示

- macOS ドライバのモジュール `_macos_usbblaster.py`、`_macos_jtag.py`、`_macos_atlantic.py` は、Tom Verbeure 氏の [intel_jtag_uart](https://github.com/tomverbeure/intel_jtag_uart) を基にしており、MIT License に従って利用しています。著作権表示とライセンス本文は各ファイルに記載しています。
- 同梱の UART エコーのソースと RAM ラッパーは、提供者の許可を得て再配布しています。表示の全文は [`src/juart/examples/NOTICE`](https://github.com/snowykr/juart-cli/blob/main/src/juart/examples/NOTICE) にあります。
- `juart-cli` 本体は [MIT License](https://github.com/snowykr/juart-cli/blob/main/LICENSE) で公開しています。

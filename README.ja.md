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

macOS では、先に 2 つのライブラリを入れます。`macos` ドライバはバージョン 0.3.0 以降に入っています。

```bash
brew install libftdi libusb
uv tool install "juart-cli>=0.3.0"
```

開発中のバージョンを使う場合は、どのプラットフォームでも `uv tool install git+https://github.com/snowykr/juart-cli` でリポジトリからインストールします。

Homebrew 以外の場所にある `libftdi` と `libusb` を使う場合は、`JUART_LIBFTDI` と `JUART_LIBUSB` に 2 つのライブラリファイルの絶対パスを設定します。

## はじめてのセッション

先に、JTAG UART を含むデザインをボードに書き込んでおきます。受信したバイトをそのまま返すデザインを、後述の「同梱サンプル」で用意しています。

Windows（PowerShell）:

```powershell
# Quartus のツールに PATH が通っていない場合だけ必要
$env:QUARTUS_ROOTDIR = 'C:\altera_lite\25.1std\quartus'
juart --list-cables
juart
```

Linux:

```bash
# Quartus のツールに PATH が通っていない場合だけ必要
export QUARTUS_ROOTDIR=/opt/intelFPGA/quartus
juart --list-cables
juart
```

macOS:

```bash
juart --list-cables
juart
```

Windows と Linux では、`juart` は `PATH` 上の `jtagconfig` または `quartus_stp` から Quartus を見つけます。`QUARTUS_ROOTDIR` や `--quartus-root` でインストール先を直接指定することもでき、その場合は指定が優先されます。

`--list-cables` はケーブルの識別子を 1 行に 1 つずつ表示します。`juart` は起動すると、`[juart] Type : to enter a command - :h shows help, :q quits.` と `[juart] Load command macros with --macro-file PATH; :macro list shows them.`（`--macro-file` で 1 個以上のマクロを読み込んだ場合は読み込んだマクロ数）を表示します。ケーブル、FPGA、JTAG UART がそれぞれ 1 つだけならすぐに接続し、`[juart] Connected: cable <cable>, device 1, instance 0.` と表示して、ステータス行が `[connected] [direct] [TRANSMIT] [pending 0 bytes] [log off] [view text]` になります。複数ある場合は、見つかったケーブルや JTAG UART の一覧が表示されるので、`--cable`、`--device`、`--instance` でターゲットを指定します。

| 入力 | 結果 |
| --- | --- |
| `a` | `juart` がそのバイトをすぐに送信します。エコーデザインが同じバイトを返し、`[RX] a` と表示されます。 |
| `:h` | コマンドとキー操作の一覧を表示します。 |
| `:d` | JTAG UART を解放し、ステータス行が `[disconnected]` になります。`:c` で再接続します。 |
| `:q` | 切断して終了します。 |

## コマンド

`:` を押すとコマンド行が開きます。`Tab` でコマンド名、`:view` と `:log` の引数、`:macro` のサブコマンドとマクロ名を補完し、`Up` と `Down` で以前のコマンドを呼び出し、`Esc` で取り消します。

コマンドの入力と貼り付けは、非 ASCII のファイル名やマクロ引数を含む印字可能な Unicode を正規化せずに受け付け、貼り付けた Tab も許可します。CR、LF とその他の制御文字は拒否します。`direct` と `buffer` モードの UART テキスト入力は印字可能な ASCII と Tab を受け付け、`:hex` は任意のバイト値を送信します。

| コマンド | 動作 |
| --- | --- |
| `:c` / `:connect` | 選択した JTAG UART に接続します。 |
| `:d` / `:disconnect` | JTAG UART を解放します。`juart` は開いたままで、未送信の入力も残ります。 |
| `:r` / `:reconnect` | 切断してから接続し直します。 |
| `:s` / `:status` | 接続状態、モード、入力コンテキスト、未送信バイト数、進行状況、表示形式、ログ、シェル、直近のエラーを表示します。 |
| `:i` / `:info` | ドライバ、ケーブル、デバイス、インスタンス、状態、ドライバの詳細を、1 行に `key: value` を 1 つずつ表示します。 |
| `:h` / `:help` | コマンドとキー操作の一覧を表示します。 |
| `:q` / `:quit` | 切断して終了します。`Ctrl+C` も同じ動作ですが、メモリコマンドやマクロの実行中は中止を要求します。 |
| `:direct` | キーを押すたびにすぐ送信します（起動時のモード）。`Enter` は `0x0D`、`Tab` は `0x09`、`Backspace` は `0x08`、`Ctrl+D` は `0x04` を送ります。 |
| `:buffer` | 最大 4096 バイトの 1 行を編集します。`Enter` は編集したバイトだけを送り、CR や LF は付けません。 |
| `:hex <pairs>` | 2 桁の 16 進数で書いた 1〜4096 バイトを送信します。例: `:hex 61 62 0d` |
| `:view text\|hex` | 受信バイトをテキストで表示するか、16 進数で表示するかを切り替えます。 |
| `:mset <instance> <file>` / `:memset` | `.mif` または `.hex` ファイルをメモリインスタンスに書き込みます。`:memeset` も使えます。 |
| `:mget <instance> <file>` / `:memget` | メモリインスタンスを新しい `.mif` または `.hex` ファイルに読み出します。 |
| `:log start <path>`, `:log stop` | セッションを新しい JSONL ファイルに記録します。`:log stop` で記録を止めます。 |
| `:macro list`, `:macro show <name>`, `:macro run <name> [arg ...]` | 読み込んだマクロの一覧や定義を表示し、または引数を渡して実行します。 |
| `:! [command]` | 切断中にシェルコマンドを実行するか、シェルを開きます。 |
| `::` | `:` そのものを送信します（`buffer` モードでは挿入します）。 |

## メモリの読み書き

```text
:mget DMEM before.mif
:mset DMEM update.mif
```

`DMEM` は、同梱の `echo_memory` デザインが持つ 256 ワード・32 ビットのメモリインスタンスです。`:mget` はインスタンスを新しいファイルに読み出し、既存のファイルは指定できません。`:mset` はファイルをインスタンスに書き込みます。転送の間、`juart` は JTAG UART を解放し、終わると接続し直します。Windows と Linux では Quartus の `quartus_stp` が転送し、macOS ではドライバ自身が転送します。メモリコマンドはセッションのケーブルを使い、FPGA はそのケーブルのチェーンにある唯一のデバイスでなければなりません。ケーブルが決まっていないセッションでは、つながっているケーブルがちょうど 1 本である必要があります。1 回の転送にかけられる時間は 120 秒までで、`--memory-timeout` で変更できます。ファイルの規則と上限は[ユーザーガイド](https://github.com/snowykr/juart-cli/blob/main/docs/user-guide.ja.md)の 5.4 節にあります。

## コマンドマクロ

コマンドマクロと Unicode コマンド入力は、バージョン 0.4.0 以降に入っています。

名前付きマクロは、`:hex`、`:mset`、`:mget` を含む既存コマンドを、パラメータを渡して 1 ステップずつ順に実行します。`juart --macro-file macros.toml` で TOML ファイルを指定すると、`juart` は接続前に 1 回だけ読み込んで検証し、`:macro run` が呼ばれたときだけマクロを実行します。ステップの引数は文字列リテラルか引数全体を置き換えるパラメータ参照で、`:!`、`:quit`、入れ子の `:macro` ステップは使えません。

失敗したステップがあるとマクロはそこで止まり、完了済みのステップの効果はそのまま残ります。実行中のマクロは `Ctrl+C` で中止できます。実行中のメモリ転送は中止され、それ以外の実行中のステップは現在の処理を完了し、次のステップは開始しません。TOML のスキーマと例は[ユーザーガイド](https://github.com/snowykr/juart-cli/blob/main/docs/user-guide.ja.md)の 5.5 節にあります。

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

ログには、送信バイト、受信バイト、接続状態の変化が 1 行 1 件の JSON レコードとして残ります。`:log start` は新しいファイルを作成して `Logging to <absolute path>.` と表示します。既存のファイルは指定できません。

## 同梱サンプル

```bash
juart --copy-examples juart-examples
cd juart-examples/fpga
quartus_sh -t build.tcl echo
quartus_pgm -c "USB-Blaster [USB-0]" -m JTAG -o "p;build/echo/output_files/echo.sof"
```

`--copy-examples` は、2 つの FPGA デザインとメモリ用スクリプトを新しいディレクトリにコピーします。`echo` は受信したバイトをすべてそのまま返します。`echo_memory` はそれに `DMEM` メモリインスタンスを加えたもので、`build.tcl echo_memory` でビルドします。どちらも DE0-CV ボード（Cyclone V 5CEBA4F23C7）向けで、ビルドには Cyclone V に対応した Quartus が必要です。ビルド結果は `build/<design>/output_files/<design>.sof` に出力されます。

`juart` は FPGA に書き込みません。`.sof` の書き込みには Windows または Linux の Quartus Programmer（`quartus_pgm`）を使い、書き込んだデザインはボードの電源が切れるまで保持されます。USB を抜くとボードの電源も切れる場合は、デザインを書き込み直してから `:connect` を実行します。どちらのデザインも、バイト `0x04`（`direct` モードの `Ctrl+D`）を受け取ると、`KEY[1]` を押すまでエコーを止めます。

## オプション

| オプション | 説明 |
| --- | --- |
| `--list-cables` | ドライバが見つけたケーブルを 1 行に 1 つずつ表示して終了します。 |
| `--list-drivers` | 各ドライバに必要なファイルがあるかどうかを表示して終了します。 |
| `--cable CABLE` | ケーブルの識別子。`--list-cables` の表示どおりに指定します。 |
| `--device DEVICE` | JTAG チェーン内での FPGA の位置。1 から数えます。既定では、JTAG UART を持つ唯一のデバイスが選ばれます。 |
| `--instance INSTANCE` | JTAG UART のインスタンス番号。0〜255。既定では、唯一のインスタンスが選ばれます。 |
| `--driver {auto,quartus,macos}` | ドライバ。既定の `auto` は、macOS では `macos`、Windows と Linux では `quartus` を選びます。 |
| `--quartus-root QUARTUS_ROOT` | Windows と Linux での Quartus のインストール先。`QUARTUS_ROOTDIR` より優先されます。どちらも指定がなければ、`PATH` 上の `jtagconfig` または `quartus_stp` からインストール先を見つけます。 |
| `--shell SHELL` | `:!` で使うシェル。既定は Windows では `COMSPEC`、それ以外では `SHELL` です。Windows では `cmd`、PowerShell、POSIX シェルを、macOS と Linux では任意のシェルを指定できます。 |
| `--hdl-dir HDL_DIR` | 自作の `memset.tcl` と `memget.tcl` を置いたディレクトリ。既定は同梱のスクリプトです。 |
| `--macro-file PATH` | 接続前にこの TOML ファイルからコマンドマクロを 1 回読み込みます。`--list-cables`、`--list-drivers`、`--copy-examples` とは併用できません。 |
| `--connect-timeout SECONDS` | 接続と `--list-cables` の制限時間。0.1〜60。既定は 3 です。 |
| `--write-timeout SECONDS` | 送信時に JTAG UART がデータを受け付けるのを待つ制限時間。0.1〜60。既定は 2 です。制限時間に達すると送信は止まり、UART は切断されます。 |
| `--memory-timeout SECONDS` | `:mset` または `:mget` 1 回の制限時間。0.1〜3600。既定は 120 です。 |
| `--copy-examples DIRECTORY` | 同梱のスクリプトと FPGA ソースを新しいディレクトリにコピーして終了します。 |
| `--version`, `--help` | バージョンまたはオプション一覧を表示して終了します。 |

`juart` は、ドライバへの 1 回の書き込みで最大 256 バイトを送ります。ドライバへの書き込みが 1 バイト以上を受け付けて戻ると、`juart` は残りのバイトに対して `--write-timeout` を計り直します。受け付けが 0 バイトのときや、受信データだけでは制限時間は変わりません。macOS では 1 バイト以上が受け付けられるとすぐに書き込みが戻りますが、`quartus` ドライバは受け付けたバイトをフラッシュしてから戻るため、フラッシュの時間も現在の制限時間に含まれます。

## ドキュメント

- ユーザーガイド: [English](https://github.com/snowykr/juart-cli/blob/main/docs/user-guide.en.md) | [日本語](https://github.com/snowykr/juart-cli/blob/main/docs/user-guide.ja.md) | [한국어](https://github.com/snowykr/juart-cli/blob/main/docs/user-guide.ko.md)
- リリースごとの変更点: [CHANGELOG.md](https://github.com/snowykr/juart-cli/blob/main/CHANGELOG.md)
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

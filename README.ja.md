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
- **サブプロセス分離された Quartus / macOS バックエンド**
  - Windows/Linux の Quartus ライブラリ（`jtag_client` / `jtag_atlantic`）と macOS の `libftdi1` / `libusb` は、UI ではなく専用子ワーカー内でのみロードします。
  - すべてのネイティブ I/O に有限のタイムアウトを設けます。Quartus は受理バイト数と flush 完了を分離し、直接 USB にアクセスする自前の `macos` ドライバはハードウェアで確認できた受理済み接頭部のみを報告し、RX/TX を独立して処理します。
- **安全な外部コマンド・シェル連携**
  - `:d`（`:disconnect`）で JTAG UART の占有を解放しつつ、CLI と未送信バッファを保持したまま待機できます。
  - 切断状態（`DISCONNECTED`）でのみ `:! [command]` から外部コマンド（FPGA プログラマ等）や対話シェルを実行でき、終了後は元の編集状態に戻って `:c`（`:connect`）で再接続できます。
- **オプトインの構造化 JSONL ログ**
  - `:log start <path>` / `:log stop` により、受理済み TX・生 RX バイト列・状態遷移・送信結果を新規 JSONL ファイルへ記録します。
  - ディスク I/O は有界キューを持つ専用ワーカープロセスに分離されており、ファイル障害やキュー溢れが起きても UART セッション自体は継続できます。
- **部分送信と再試行の処理**
  - 0 バイト受理が確定した失敗では、明示的に再試行できるようテキストバッファを保持します。
  - 部分受理または配送不確定の失敗では、重複送信を防ぐため自動再送を行わず、エディタをクリアしたうえで受理バイト数と復元用スナップショットを表示します。

## 動作要件

- **Python**: 3.12 以上（64-bit）
- **パッケージマネージャ**: [`uv`](https://docs.astral.sh/uv/)（推奨）または標準の `pip` + `venv`
- **Windows/Linux のベンダー環境**: Python ランタイムのアーキテクチャと一致する Intel/Altera Quartus（または Quartus Programmer）
  - ネイティブ Windows x64 Python + Quartus `bin64`（`jtag_client.dll`, `jtag_atlantic.dll`, `jtagconfig.exe`）
  - Linux x64 Python + Quartus `linux64`（`libjtag_client.so`, `libjtag_atlantic.so`, `jtagconfig`）
- **macOS**: Python とアーキテクチャが一致する Homebrew ライブラリ（`brew install libftdi libusb`）。arm64 では `/opt/homebrew/opt/libftdi/lib/libftdi1.dylib` と `/opt/homebrew/opt/libusb/lib/libusb-1.0.dylib`、x86_64 では `/usr/local/opt/libftdi/lib/libftdi1.dylib` と `/usr/local/opt/libusb/lib/libusb-1.0.dylib` を使用します。別の場所にあるライブラリを使う場合は、環境変数 `JUART_LIBFTDI` と `JUART_LIBUSB` にそれぞれの dylib の絶対パスを指定します。元エンジンの Python フォークパッケージや別の Python バインディングは不要で、標準の `ctypes` を子ワーカー内でのみ使用します。wheel/sdist は自前の Python モジュールを含みますが、ネイティブ dylib は同梱しません。macOS の UART 接続とメモリ操作に Quartus の導入は不要です。
- **ハードウェア**: JTAG UART 回路が書き込み済みの FPGA。Windows/Linux はケーブル OS ドライバと稼働中の JTAG サーバーが必要です。macOS は JTAG サーバーを介さず直接 USB にアクセスするため、OS の権限と USB を占有するドライバ・他ツールを確認してください。
  - macOS の実機確認範囲は **DE0-CV（5CEBA4F23C7）・USB-Blaster I（serial `91d28408`）・macOS arm64** の構成です。任意のハードウェア・トポロジーへの対応を意味せず、入れ子の階層は未対応です。確認内容と制限は[ユーザーガイド §7.4](docs/user-guide.ja.md#74-macos-統合バックエンドの実機確認範囲)を参照してください。
  - Tcl サンプルスクリプトと FPGA デザインのソースは同梱しますが、Quartus ツール、ベンダーライブラリ/IP 実装、ケーブルドライバの導入と FPGA の書き込みは別途必要です。ビルド済み `.sof` ビットストリームを提供する場合は、wheel ではなく個別のリリースアセットとして配布します。呼び出す外部コマンド・Tcl スクリプトはユーザー権限で動作し、サンドボックス化されていません。

## クイックスタート

macOS 統合は現在のソースと、そこから新しくビルドしたパッケージの機能です。既存 PyPI リリースへの収録を意味せず、この変更で新しいリリースは公開しません。

### PyPI からインストール

```bash
uv tool install juart-cli
juart --help
```

または、有効化した仮想環境で `python -m pip install juart-cli` を実行します。どちらもソースのチェックアウトは不要です。この方法でインストールした場合、以下の例では `uv run juart` の代わりに `juart` を使います。

### ソースのチェックアウトから `uv` でインストール

```bash
uv sync --dev
uv run juart --help
```

### ソースのチェックアウトから `pip` でインストール

```powershell
# PowerShell (Windows)
python -m venv .venv
.venv\Scripts\python.exe -m pip install -e .
.venv\Scripts\juart.exe --help
```

```bash
# Linux / macOS (bash)
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/juart --help
```

> `pip` 環境では、`uv run juart` の代わりに `.venv\Scripts\juart.exe`（または仮想環境有効化後の `juart` / `python -m juart`）を使用してください。

### 実機への接続

Windows/Linux では Quartus のインストール先を指定し、接続前にドライバとケーブルを確認します。macOS は後述の専用例を使用してください。

```powershell
# PowerShell (Windows) — 実際の Quartus インストールパスに置き換えてください
$env:QUARTUS_ROOTDIR = 'C:\altera_lite\25.1std\quartus'
uv run juart --list-drivers
uv run juart --list-cables

# 対話ターミナルを起動（対象が一意であれば自動接続）
juart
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

```bash
# macOS — Python と同じアーキテクチャの Homebrew を使用
brew install libftdi libusb
uv run juart --list-drivers
uv run juart --list-cables
uv run juart --driver macos
```

デフォルトの `--driver auto` は Darwin で `macos`、対応する Windows/Linux で `quartus` を選びます。互換性のないドライバを明示するとエラーになり、他のドライバには切り替えません。`--list-drivers` はタブ区切りで `quartus` と `macos` の 2 行を表示し、ファイル・プラットフォームのメタデータのみを検査します。ライブラリのロードや USB スキャンは行いません。`auto` は選択規則であり、独立したドライバ行ではありません。macOS では明示的な `--quartus-root` をハードウェアアクセス前に拒否し、環境の `QUARTUS_ROOTDIR` は無視します。メモリコマンド（`:mset`/`:memeset`、`:mget`/`:memget`）は macOS でも Quartus なしでネイティブに動作します（[メモリの読み書き](#メモリの読み書き)を参照）。

macOS の `--cable` には、現在の `--list-cables` が表示する正確な `usbblaster:<pid4hex>:<bus>:<address>:<serialUTF8hex-or-dash>` 識別子を指定します。PID は 4 桁の 16 進数、bus/address は 10 進数、serial は UTF-8 バイトの 16 進数（なければ `-`）です。抜き差しで bus/address は変わることがあり、古い識別子から別のケーブルへ自動的に接続し直すことはありません。`--device` は正の番号で、TDO に最も近いデバイスが `1` です。`--instance` は実際に検出したランタイム ID `0`〜`255` であり、HDL の要求 ID・ハブアドレス・一覧の添字ではありません。省略した指定は対応対象が一意な場合だけ補完し、不完全なスキャン・曖昧な対象・重複ランタイム ID は拒否します。入れ子の階層は未対応です。

一度に選択する対象は一つです。同じ OS アカウント・状態ディレクトリの共通ロックと、元エンジン互換のケーブルロックを併用し、ワーカーの終了・回収を確認するまで所有を維持します。別の UART を選ぶ前や `:!` でシェルを開く前に、`:d` で解放を完了してください。ケーブルロックのキーは固定 VID と PID/bus/address であり、serial は選択用メタデータにすぎません。

CLI は `juart` コマンドまたは `python -m juart` のどちらからでも起動できます。CMD、Git Bash、Cygwin の `PATH` 設定、WSL の詳細は[運用ランブック・ユーザーガイド](docs/user-guide.ja.md)を参照してください。

## 同梱サンプル

この機能は現在のチェックアウトとそこからビルドした wheel に含まれ、公開済みの PyPI 0.2.0 にはありません。ソースチェックアウトでは、以下の `juart` を `uv run juart` に置き換えてください。

wheel と sdist には、`juart` パッケージ内の `examples/scripts/memset.tcl`、`examples/scripts/memget.tcl`、および `examples/fpga` の FPGA ソースが含まれます。FPGA サンプルの対象は **Cyclone V 5CEBA4F23C7 搭載の DE0-CV** です。`echo` は JTAG UART バイトエコーを提供し、`echo_memory` はメモリの読み書きコマンド用の編集可能なメモリインスタンスを追加します。他のボードではデバイスとピン割り当ての変更が必要で、汎用ハードウェアデザインではありません。

サンプル一式を**新規**ディレクトリへコピーし（既存の出力先は拒否）、別途インストールした Quartus ツールを `PATH` に設定してビルドします。

```bash
juart --copy-examples ./juart-examples
cd juart-examples/fpga
quartus_sh -t build.tcl echo
# または UART エコー + メモリのサンプルをビルド:
quartus_sh -t build.tcl echo_memory
```

`juart` で接続する前に、Quartus Programmer で生成された `.sof` を対応するボードに書き込んでください。Python パッケージにビルド済みビットストリームは含まれません。サンプルの著作権・ライセンス表示は保持してください。ベンダー IP 実装にはプロジェクトの MIT ライセンスではなく、各ベンダーのライセンスが適用されます。

## CLI オプション

| オプション | 説明 |
| --- | --- |
| `--version` | バージョンを表示して終了します。 |
| `--driver {auto,quartus,macos}` | デフォルト `auto`: Darwin は `macos`、対応する Windows/Linux は `quartus`。互換性のない明示指定は拒否します。 |
| `--list-drivers` | `quartus` / `macos` の 2 行でプラットフォーム・必須ファイルのメタデータを確認（ネイティブロード・USB スキャンなし）。 |
| `--list-cables` | 選択ドライバでローカルケーブルを列挙（Quartus: `jtagconfig --listhardware`、macOS: 隔離ワーカーによる直接 USB 検出）。 |
| `--cable CABLE` | `--list-cables` で表示された正確なケーブル識別子。 |
| `--device N` | 正の JTAG デバイス番号（macOS では TDO に最も近いデバイスが `1`）。 |
| `--instance N` | JTAG UART ランタイム ID（`0`〜`255`）。macOS では HDL ID・ハブアドレス・一覧の添字ではありません。 |
| `--quartus-root PATH` | Quartus インストール先（`QUARTUS_ROOTDIR` より優先）。macOS は明示指定を拒否し、環境変数は無視します。 |
| `--shell PATH` | `:!` で使用するシェル実行ファイル（`cmd`, `powershell`, `pwsh`, `sh`, `bash`, `zsh`, `dash`, `ksh`, `fish`, `csh`, `tcsh`。macOS と Linux ではその他のシェルも使用できます）。 |
| `--hdl-dir PATH` | `memset.tcl` / `memget.tcl` を含むカスタムスクリプトディレクトリ。デフォルトは同梱スクリプトです。 |
| `--copy-examples DIRECTORY` | 同梱スクリプトと FPGA ソースを新規ディレクトリにコピーして終了します。既存の出力先は上書きしません。 |

> `--list-drivers`、`--list-cables`、`--copy-examples` は排他指定であり、非対話モードで実行されます。対話セッションの起動には TTY が必要です。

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
| `:q` / `:quit`, `Ctrl+C` | リソースを解放し、記録中のログをフラッシュ・終了して抜けます。メモリ操作中の `Ctrl+C` は終了せず、その操作のみ取り消します。 |
| `:hex <pairs>` | 空白区切り 2 桁 HEX（1〜4096 バイト）を厳密送信（空バッファかつアイドル接続時のみ）。 |
| `:view text\|hex` | 受信表示をエスケープ済みテキストと大文字 HEX 表示の間で切り替えます。 |
| `:log start <path>` | 新規 JSONL ログファイルを排他作成して記録開始（空白を含むパスは引用符で囲みます）。 |
| `:log stop` | 記録中の JSONL ログをフラッシュして閉じます。 |
| `:memset <instance> <filename>` / `:mset <instance> <filename>` | `.mif` または `.hex` ファイルからメモリインスタンスへ書き込みます（`:memeset` も使用できます）。 |
| `:memget <instance> <filename>` / `:mget <instance> <filename>` | メモリインスタンスを新規 `.mif` または `.hex` ファイルへ読み出します。既存の出力先は拒否します。 |
| `:! [command]` | 外部コマンドを実行、または対話シェルを起動（事前に `:d` で `DISCONNECTED` 状態にする必要があります）。 |
| `::` | リテラルの `:` を送信（`direct`）または挿入（`buffer`）します。 |
| `Esc` | コマンド入力のキャンセル、または `buffer` モード中の未送信入力をクリアします。 |
| `Tab`, `Up` / `Down` | コマンド補完とセッション内コマンド履歴の参照（コマンド入力時）。 |

## メモリの読み書き

Windows/Linux では Quartus の `quartus_stp` でメモリコマンドを実行します。macOS では `--driver macos`（macOS のデフォルト）が Quartus なしでネイティブに実行し、同梱スクリプト・安全チェック・UART の扱いは Windows/Linux と共通です。macOS のメモリツールは隔離された子プロセスで動作し、UART と同じ juart 共通のハードウェアロックを保持します。

macOS では、`juart` を実行する Python に tkinter 経由の Tcl が含まれている必要があります。uv が管理する Python（例: ソースチェックアウトでの `uv run juart`）には含まれています。Homebrew の Python を使う場合は、対応する `python-tk` formula を導入する方法もあります。確認は `python -c "import tkinter; tkinter.Tcl()"` で行えます。Tcl がない場合、メモリコマンドは事前検査で `this Python has no Tcl (tkinter) for memory scripts; run juart with a Python that includes tkinter, such as a uv-managed Python` を表示して失敗し、UART は接続されたままです。

macOS のメモリアクセスは、USB-Blaster 経由の DE0-CV Cyclone V 5CEBA4F23C7（IDCODE `0x02B050DD`）で実機確認済みです。確認範囲は 2・7・8・32・40 ビット幅の RAM インスタンス、`.mif` と `.hex`、Quartus 25.1std のダンプと照合した全体・部分・オフセット指定の読み書き、カスタム `--hdl-dir` スクリプト、タイムアウト・取り消しからの復旧です。このボードでの実測速度は、32 ビットワードで読み出し約 5,000 ワード/秒、書き込み約 8,500 ワード/秒です。バージョン 0 の SLD メモリノードを含むデザインは受け付けないため、現行の Quartus で再ビルドしてください。ファイルの解釈は一定のサイズ上限の範囲で Quartus の MIF / Intel HEX の挙動に合わせており、規則と上限は[ユーザーガイド](docs/user-guide.ja.md)にまとめています。

**更新前に旧バージョンのすべての `juart` セッションを終了し、ワーカーの停止を確認してください。** 旧バージョンや他の JTAG アプリケーションは共通ロックに参加せず、自動検出・停止されません。メモリ操作と同時に実行しないでください。

`:memeset` / `:mset` は UART 切断前に入力ファイルの非公開コピーを作成します。その後に元ファイルを編集・置換しても、その操作の入力は変わりません。ツールの解放確認後にコピーを削除しますが、プロセスの強制終了により非公開の一時ファイルが残る場合があります。ダンプはまず非公開の一時領域に書き込み、既存ファイルを上書きせずに新しい出力先へコピー・公開します。出力先のファイルシステムはハードリンクをサポートする必要があります（NTFS、ext4 など）。非対応の場合は既存の出力先を上書きせずに失敗します。

Linux のメモリ操作には **カーネル 5.3 以降**と動作可能な `pidfd_open` / `pidfd_send_signal` が必要で、ツール起動前に対応状況を確認します。同じ OS アカウント・状態ディレクトリでは、ハードウェアを所有できる `juart` は一つだけです。UART 接続はワーカーの終了・回収まで共通ロックを保持するため、別プロセスからメモリにアクセスする前に切断してください。

メモリコマンドには互換性のあるメモリ対応 FPGA デザインが必要で、Windows/Linux では別途インストールした Quartus `quartus_stp` も必要です。デフォルトで同梱の `memset.tcl` / `memget.tcl` サンプルを使うため、スクリプトディレクトリの設定なしで `juart` を起動します。確認済みのカスタムスクリプトに置き換える場合のみ `--hdl-dir` を指定し、Windows Python にはネイティブ Windows パスを渡します。

```powershell
juart --hdl-dir "C:/my-scripts"
```

Cygwin から Windows Python を起動してカスタムスクリプトを指定する場合は、ディレクトリを変換します（以下は POSIX シェル専用の構文です）。

```bash
juart --hdl-dir "$(cygpath -w /path/to/my-scripts)"
```

macOS では POSIX パスを指定します。

```bash
juart --hdl-dir ~/my-scripts
```

macOS のカスタムスクリプトでも、Quartus のインシステムメモリ用 Tcl コマンド `get_hardware_names`、`get_device_names`、`get_editable_mem_instances`、`begin_memory_edit`、`end_memory_edit`、`read_content_from_memory`、`write_content_to_memory`、`save_content_from_memory_to_file`、`update_content_to_memory_from_file`（`-timeout` オプションを含む）と `qexit -success` / `qexit -error`（`quartus_stp` と同じく終了ステータス 0 / 3）を同じように使えます。macOS で使えるのは、これらのコマンドと、メッセージを出力する `post_message` です。`package require ::quartus::insystem_memory_edit` は成功しますが、その他の Quartus Tcl パッケージやコマンド、`quartus(version)` などの変数はありません。スクリプトは Python に含まれる Tcl（8.6 または 9.0）で動作し、ケーブル名は `--list-cables` が表示する形式です。macOS では、`begin_memory_edit` はそのデバイスで直近に `get_editable_mem_instances` が返した一覧と異なるインスタンスを拒否します。また各データコマンドは、データ転送の直前にそのメモリノードの記述を読み直し（確認したボードで約 50 ms）、編集中にインスタンスが変わっていれば実行しません。メモリコマンドがデータを転送している最中の FPGA 再構成はこの確認の対象外のため、メモリコマンドの実行中は FPGA を再構成しないでください。

ワイルドカードを使わず、一意に識別できるメモリインスタンスの正確な名前と小文字の `.mif` または `.hex` 拡張子を指定します。相対メモリファイルパスは現在の作業ディレクトリ基準で解決され、空白を含むパスは引用符で囲みます。Windows プロセスに絶対パスを渡す場合は `/cygdrive/...` ではなく、ネイティブ Windows パス（例: `"C:/work/memory files/input.mif"`）を使用します。

```text
:memeset ram_inst "memory files/input.mif"
:memget ram_inst "memory files/readback.hex"
```

`:mset` と `:mget` は別名です。`:memget` / `:mget` には新規出力ファイルを指定してください。既存ファイルは上書きしません。安全チェックでは、セッションで選択したケーブルを使用します（ケーブルを選択していない場合は、接続されているケーブルがちょうど 1 本である必要があります）。そのケーブルのチェーン上の単一 FPGA と、一意に完全一致するメモリ名のみを許可します。`juart` 自体は FPGA のプログラミングやフラッシュ書き込みを要求しません。ただし、**Tcl スクリプトはサンドボックス化されていない信頼対象のコード**であり、ユーザー権限でハードウェアのプログラミング・フラッシュ書き込みや他のツール実行が可能です。カスタムの置き換えも含め、確認済みのメモリ専用スクリプトのみ使用してください。対象の検査はスクリプトの任意の動作までは制限しません。

ツール実行前に UART を自動切断します。ツールが失敗した場合も、プロセスが安全に終了・回収された後で、実行前に接続していた UART のみ再接続します。それ以外は切断状態を維持します。未送信バッファは保持され、自動再送されません。ツール出力は端末へリアルタイム表示され、stdout/stderr 合計の上限は 1 MiB、タイムアウトは 120 秒です。ツールや再接続の失敗も表示されます。既存の `:!` シェル連携は引き続き利用でき、事前に `:d` による手動切断が必要です。

## 開発とテスト

```bash
# ハードウェア非依存の単体・結合テストを実行
uv run pytest

# Ruff でリントを実行
uv run ruff check .

# wheel および sdist をビルド
uv build
```

**macOS の実機確認**: 上記構成で、インストール済みの自前バックエンドによる 65,536 バイトの厳密エコー、フロー制御付き 1 MiB エコー（実測 600.5 秒）、105 回の接続・解放サイクル、および受信を排出しない場合のタイムアウト・取り消し・ワーカー強制終了を確認しました。

実際の抜線はプローブ間に発生し、この構成では USB ケーブルがボードにも給電するため、**USB 切断とボード電源喪失の複合事象**です。再接続後に再列挙・IDCODE `02b050dd` の再確認・既知の `echo_memory` SRAM イメージ復元を行い、新しいタグ付き 65,536 バイトの厳密エコーは PASS でした。ボード通電を保った USB 単独障害や、ネイティブ write 実行中の抜線を実証したものではありません。元エンジンの過去の結果は由来の記録であり、この統合の認証ではありません。この限定された UART 実装範囲の最終アーキテクチャ・QA・受け入れレビューは合格しました。リリース済み・特定バージョン収録済みという主張ではありません。

[`tests/test_hardware.py`](tests/test_hardware.py) の実機受け入れテストはデフォルトではスキップされます。バイトエコー（ループバック）動作を行う任意の JTAG UART デザインを書き込んだ実機に対して実行する場合のみ、`JUART_RUN_HARDWARE=1` を明示してください。サポート対象の Windows/Linux ベンダー環境では、`juart-cli` は標準の Intel/Altera JTAG UART IP を備えた互換 FPGA デザインと通信できます。同梱サンプルは上記の DE0-CV デバイスを対象とします。これらの既存検証は、新 macOS バックエンドの実機合格を意味しません。今回の macOS 実機検証キャンペーンでは、`Ctrl+D` を含むすべての経路での `0x04` 送信とフラッシュ書き込みを禁止します。一般製品としての `Ctrl+D` → `0x04` の動作は変わりません。

macOS では、`JUART_RUN_MACOS_MEMORY=1 JUART_MACOS_MEMORY_INSTANCE=<name> uv run pytest -q tests/test_macos_memory_hardware.py` が別途のオプトインのメモリ往復テストです。実際の UART を使う Session 経由で、インスタンスを `.mif` と `.hex` に読み出し、全ワードを反転した内容を書き込んで読み戻し、比較したあと、元の内容を復元して確認します。FPGA のプログラミングは行いません。

## リリース（管理者向け）

CI はロックファイル固定の依存関係、Ruff、Windows/Linux/macOS のテスト、ビルドしたパッケージの pip/uv インストールを検証します。ホスト型 CI では FPGA 実機テストを実行しません。

初回設定:

1. ワークフローを `main` に push し、リポジトリの Settings → Environments で **`pypi`** 環境を作成します。利用可能なら承認保護も設定します。
2. [PyPI Publishing](https://pypi.org/manage/account/publishing/) で **pending publisher** を登録します。プロジェクト `juart-cli`、所有者 `snowykr`、リポジトリ `juart-cli`、ワークフローファイル名 **`publish.yml`**、環境 **`pypi`** を指定します。既存の PyPI プロジェクトがある場合は、その trusted publisher を設定します。API トークンの secret は不要です。

各リリースの手順（全体の手順は [RELEASING.md](https://github.com/snowykr/juart-cli/blob/main/RELEASING.md) にあります）:

1. `pyproject.toml` と `src/juart/__init__.py` のバージョンを揃え、`uv lock` を実行します。`CHANGELOG.md` の `## [Unreleased]` セクションを `## [<バージョン>] - <日付>` に改名し、その上に空の `## [Unreleased]` を新しく置いてから、この変更を `main` に反映します。`X.Y.Z` または `X.Y.Zrc1` などのプレリリース形式を使います。
2. `main` で **Actions → Prepare release → Run workflow** を実行します。検証後、対象コミットに対して `v<バージョン>` の下書きを作成し、リリースノートは changelog の該当バージョンのセクションから取ります。そのセクションがない場合や空の場合、ワークフローは停止します。既存タグは再利用しません。
3. 下書きを確認し、自分で **Publish release** を押します。**Publish release** ワークフローがタグ・バージョン・main の履歴を確認し、CI を再実行して、検証済み wheel/sdist を OIDC で PyPI に公開します。同じファイルと `SHA256SUMS` を GitHub リリースにも添付します。

下書きの作成だけでは PyPI に公開されません。別のワークフローが `GITHUB_TOKEN` でリリースを公開しても後続ワークフローは起動しないため、最終公開は手動で行います。リポジトリが非公開でも PyPI パッケージは公開され、公開済みバージョンは上書きできません。一部のファイルだけがアップロードされた場合は PyPI の状態を確認してから対処してください。既存ファイルは自動でスキップしません。GitHub の添付だけが失敗した場合は、成功した PyPI ジョブではなく失敗した添付ジョブだけを再実行します。

初回公開の成功後は、`pip install juart-cli` または `uv tool install juart-cli` でインストールして `juart` を実行できます。Windows/Linux の Quartus・ケーブルドライバと、macOS の Homebrew ネイティブライブラリは別途必要です。macOS 統合の記述は現在のソースと新しくビルドしたパッケージが対象であり、この変更で新しいリリースは公開されません。

## ドキュメント

- **ユーザーガイド / 運用ランブック**
  - [English (`docs/user-guide.en.md`)](docs/user-guide.en.md)
  - [日本語 (`docs/user-guide.ja.md`)](docs/user-guide.ja.md)
  - [한국어 (`docs/user-guide.ko.md`)](docs/user-guide.ko.md)

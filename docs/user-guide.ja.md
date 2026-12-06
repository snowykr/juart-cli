[English](user-guide.en.md) | [日本語](user-guide.ja.md) | [한국어](user-guide.ko.md) · [README](../README.ja.md)

# juart ユーザーガイド

このガイドでは、`juart` のインストール、ボードへの接続、日常の使い方、メモリの読み書き、トラブルシューティング、テストスイートを説明します。

---

## 1. インストールとセットアップ

### 1.1 必要なもの

| 項目 | Windows | Linux | macOS |
| --- | --- | --- | --- |
| Python | 3.12 以降、x64 | 3.12 以降、x64 | 3.12 以降、arm64 または x86_64 |
| ドライバ | `quartus` | `quartus` | `macos`（内蔵） |
| インストールするソフトウェア | Quartus またはスタンドアロン版 Quartus Programmer | Quartus またはスタンドアロン版 Quartus Programmer | Python と同じアーキテクチャの Homebrew 版 `libftdi` と `libusb` |
| `juart` が使うファイル | `bin64\jtag_client.dll`、`bin64\jtag_atlantic.dll`、`bin64\jtagconfig.exe` | `linux64/libjtag_client.so`、`linux64/libjtag_atlantic.so`、`linux64/jtagconfig` | §2.1 に挙げる 2 つのライブラリ |
| ケーブルへのアクセス | ケーブルの OS ドライバと Quartus の JTAG サーバー | Quartus の JTAG サーバー（`jtagd`）と、ケーブルを使う権限 | USB への直接アクセス。ほかのプログラムがケーブルを使っていないこと |
| メモリコマンドに追加で必要なもの | `bin64\quartus_stp.exe` | `linux64/quartus_stp` と Linux カーネル 5.3 以降 | Tcl を含む Python（§1.3） |

FPGA には、JTAG UART を含むデザインをあらかじめ書き込んでおきます。`juart` は FPGA にもフラッシュにも書き込みません。同梱デザインのビルドと書き込みの方法は §1.4 にあります。

Quartus のツール、ベンダーのライブラリ、ケーブルドライバ、Homebrew のライブラリは別途インストールします。Python パッケージには、ベンダーのライブラリも FPGA のビットストリームも入っていません。`:!` で起動するコマンドと、`--hdl-dir` で指定する Tcl スクリプトは、`juart` を実行したユーザーの権限で動きます。

### 1.2 juart のインストール

```bash
uv tool install juart-cli
juart --version
```

pip を使う場合は、仮想環境の中で `python -m pip install juart-cli` を実行します。`juart` と `python -m juart` は同じプログラムを起動します。

macOS では、先に 2 つのライブラリを入れてから、リポジトリから `juart` をインストールします。

```bash
brew install libftdi libusb
uv tool install git+https://github.com/snowykr/juart-cli
```

macOS ドライバと同梱サンプルは、0.2.0 の次のリリースに入ります。それまではリポジトリからインストールしてください。同じ `git+https` コマンドは Windows と Linux でも使えます。

ソースのチェックアウトから実行する方法は §8.1 にあります。

### 1.3 メモリコマンドの準備

`:mset` と `:mget` は、`memset.tcl` と `memget.tcl` という 2 つの Tcl スクリプトを実行します。どちらもパッケージに同梱されており、`--hdl-dir` で別のディレクトリを指定しないかぎり、`juart` は同梱のものを使います。

**Windows と Linux** では、`--quartus-root` または `QUARTUS_ROOTDIR` が指す Quartus の `quartus_stp` がスクリプトを実行します。

**macOS** では `juart` の中でスクリプトを実行し、Python が tkinter 経由で提供する Tcl インタプリタを使います。uv が管理する Python には Tcl が入っています。Homebrew の Python では、対応する `python-tk` フォーミュラを入れると使えるようになります。次のコマンドは `PATH` 上の `python3` を調べます。`juart` は、メモリコマンドを始めるたびに自身の Python を調べます。

```bash
python3 -c "import tkinter; tkinter.Tcl()"
```

Tcl のない Python では、UART を解放する前にメモリコマンドが止まり、`Memory preflight failed: this Python has no Tcl (tkinter) for memory scripts; run juart with a Python that includes tkinter, such as a uv-managed Python` と表示されます。`uv tool install --managed-python` でインストールすると、uv が管理する Python が選ばれます。

自作のスクリプトを使うときは、そのディレクトリを渡します。ネイティブ Windows の Python には Windows 形式のパスを指定します。

```powershell
juart --hdl-dir "C:/my scripts"
```

Cygwin からは、`juart` を動かすネイティブ Windows の Python に合わせてパスを変換します。

```bash
juart --hdl-dir "$(cygpath -w /path/to/my-scripts)"
```

macOS と Linux では POSIX 形式のパスを指定します。

```bash
juart --hdl-dir ~/my-scripts
```

macOS のスクリプトから呼び出せる Quartus のインシステムメモリコマンドは、`get_hardware_names`、`get_device_names`、`get_editable_mem_instances`、`begin_memory_edit`、`end_memory_edit`、`read_content_from_memory`、`write_content_to_memory`、`save_content_from_memory_to_file`、`update_content_to_memory_from_file` です。それぞれ `-timeout` オプションも使えます。`qexit -success` と `qexit -error` も使え、終了ステータスは `quartus_stp` と同じ 0 と 3 です。それ以外の Quartus Tcl パッケージやコマンドは macOS にはありません。

macOS の `begin_memory_edit` は、そのデバイスに対する直近の `get_editable_mem_instances` の結果と異なるインスタンス一覧を受け付けません。データを扱う各コマンドは、転送の直前に対象メモリノードの情報を読み直し、インスタンスが変わっていれば中止します。メモリコマンドの実行中は、FPGA のコンフィグレーションを変えないでください。

スクリプトは信頼して実行するコードです。`juart` を実行したユーザーの権限で動き、ほかのツールを起動することもできます。中身を確認したスクリプトを使ってください。

### 1.4 同梱 FPGA サンプル

`juart --copy-examples DIRECTORY` は、同梱のスクリプトと FPGA ソースを新しいディレクトリにコピーして終了します。Quartus もボードも必要なく、すでに存在するディレクトリは指定できません。

```bash
juart --copy-examples juart-examples
cd juart-examples/fpga
quartus_sh -t build.tcl echo
# メモリインスタンス付きのエコーデザインをビルドする場合:
quartus_sh -t build.tcl echo_memory
```

| デザイン | 内容 |
| --- | --- |
| `echo` | 受信したバイトをすべてそのまま返す JTAG UART。`HEX1` と `HEX0` に、最後に受信したバイトが表示されます。 |
| `echo_memory` | 同じエコーに、`:mset` と `:mget` で使う 256 ワード・32 ビットのメモリインスタンス `DMEM` を加えたもの。`HEX1` と `HEX0` には、`SW[7:0]` が指すアドレスの `DMEM` ワードの下位バイトが表示されます。 |

どちらのデザインも DE0-CV ボード（Cyclone V 5CEBA4F23C7）向けで、デバイスとピン割り当ては `build.tcl` が設定します。ほかのボードで使うには、そのボードに合わせたデバイスとピンの設定が必要です。ビルドには Cyclone V デバイスに対応した Quartus が必要で、`quartus_sh` に `PATH` が通っていなければなりません。プロジェクトは `fpga/build/<design>/` に、ビットストリームは `fpga/build/<design>/output_files/<design>.sof` に出力されます。

ビットストリームは、Windows または Linux の Quartus Programmer を使い、`fpga` ディレクトリから書き込みます。

```bash
quartus_pgm -c "USB-Blaster [USB-0]" -m JTAG -o "p;build/echo/output_files/echo.sof"
```

`-c` には、`jtagconfig` が表示するケーブル名を指定します。`juart` は FPGA に書き込みません。書き込んだデザインは、ボードの電源が切れるまで保持されます。

2 つのデザインがバイト `0x04` を受け取ったときの動作は §4.4 で説明します。サンプルのソースに適用されるライセンス表示は §9 にまとめています。

---

## 2. ターゲットの検出と接続

### 2.1 ドライバの確認とケーブルの一覧

既定の `--driver auto` は、macOS では `macos` を、Windows と Linux では `quartus` を選びます。そのプラットフォームで使えないドライバを指定するとエラーになります。

`--list-drivers` は、ドライバごとに 1 行ずつ、名前、`available` または `unavailable`、詳細をタブ区切りで表示します。確認するのはファイルの有無だけです。`--list-cables` は、選択したドライバでつながっているケーブルを調べ、識別子を 1 行に 1 つずつ表示します。

```powershell
# PowerShell (Windows)
$env:QUARTUS_ROOTDIR = 'C:\altera_lite\25.1std\quartus'
juart --list-drivers
juart --list-cables
```

```bash
# Bash (Linux)
export QUARTUS_ROOTDIR=/opt/intelFPGA/quartus
juart --list-drivers
juart --list-cables
```

```bash
# macOS
brew install libftdi libusb
juart --list-drivers
juart --list-cables
```

Windows と Linux では、`bin64` または `linux64` を含むディレクトリを `QUARTUS_ROOTDIR` に設定するか、`--quartus-root` で渡します。macOS では `--quartus-root` はエラーになり、`QUARTUS_ROOTDIR` は無視されます。

macOS ドライバが読み込むのは、次の 2 つのファイルだけです。

| Python のアーキテクチャ | libftdi1 | libusb |
| --- | --- | --- |
| arm64 | `/opt/homebrew/opt/libftdi/lib/libftdi1.dylib` | `/opt/homebrew/opt/libusb/lib/libusb-1.0.dylib` |
| x86_64 | `/usr/local/opt/libftdi/lib/libftdi1.dylib` | `/usr/local/opt/libusb/lib/libusb-1.0.dylib` |

準備が整った macOS 環境では、次のように表示されます。

```text
quartus	unavailable	Quartus requires native Windows x64 or Linux x64 Python and matching libraries.
macos	available	Homebrew libftdi/libusb files found; architecture, permissions and USB ownership are checked in the worker.
```

`available` は、ファイルが存在することを表します。ドライバは、接続するときやケーブルを一覧表示するときに、ライブラリを読み込み、USB の権限を確認します。ケーブルが 1 本もつながっていない場合、`--list-cables` はステータス 1 で終了します。このとき表示されるのは `No JTAG cables detected.` か、Quartus の `jtagconfig` 自身が失敗を報告した場合の `jtagconfig discovery failed: ...` です。

### 2.2 起動とターゲットの指定

ケーブル、FPGA、JTAG UART がそれぞれ 1 つだけなら、ターゲットのオプションなしで `juart` を起動します。

```bash
juart
```

候補が複数あるときは、ターゲットを指定します。

```bash
juart --cable "USB-Blaster [USB-0]" --device 1 --instance 0
```

- `--cable`: 識別子。`--list-cables` の表示どおりに指定します。
- `--device`: JTAG チェーン内での FPGA の位置。1 から数えます。
- `--instance`: JTAG UART のインスタンス番号。0〜255。

macOS のケーブル識別子は `usbblaster:<pid>:<bus>:<address>:<serial>` という形式です。順に、4 桁の 16 進数で表した USB プロダクト ID、10 進数の USB バス番号とアドレス、シリアル番号の UTF-8 バイト列を 16 進数にしたものです。ケーブルがシリアル番号を返さない場合、最後の項目は `-` になります。ケーブルを挿し直すとバス番号とアドレスが変わることがあるので、識別子は `--list-cables` を実行し直してコピーしてください。現在のどのケーブルにも一致しない識別子はエラーになります。

```bash
juart --cable 'usbblaster:6001:1:2:-' --device 1 --instance 0
```

macOS では、TDO に最も近いデバイスがデバイス 1 です。`--instance` には、JTAG UART が実行時に報告するインスタンス番号を指定します。ターゲットのオプションの有無にかかわらず、ドライバは接続前にチェーン全体をスキャンします。受け付けるチェーンの条件は §7.1 にあります。

Windows と Linux では、次の Quartus ツールでチェーンとノードを詳しく確認できます。

```bash
jtagconfig --debug
```

### 2.3 起動時の動作とワーカープロセス

- **起動時にボードがない場合**: `juart` は `Connection failed: ...` と表示し、`disconnected` 状態のまま開き続けます。原因を取り除いてから `:c` で接続します。
- **ワーカープロセス**: 各ドライバは、ネイティブライブラリを別のワーカープロセスで読み込みます。ターミナル側のプロセスは読み込みません。接続の試行は 3 秒で打ち切られます。
- **同時に 1 セッション**: OS アカウントごとに 1 つの `juart` プロセスが、ケーブルの検出からワーカーの終了までハードウェアを保持します。2 つ目のセッションには、ハードウェアが使用中であることが表示されます。
- **自動再送なし**: タイムアウト、送信の失敗、再接続のあとで、`juart` が自分から送り直すことはありません。そのときの表示は §6.1 で説明します。
- **終了**: `juart` プロセスが終了すると、macOS のワーカーは約 5 秒以内に終了してケーブルを解放します。

---

## 3. ターミナルとシェル

`:!` は、`--shell` で指定したシェルを使います。指定がなければ、Windows では `COMSPEC`、それ以外では `SHELL` を使います。対応しているシェルは `cmd`、`powershell`、`pwsh`、`sh`、`bash`、`zsh`、`dash`、`ksh`、`fish` です。

### 3.1 ネイティブ Windows（PowerShell、CMD、Git Bash）

ネイティブ Windows の x64 Python と、Windows 版 Quartus（`bin64`）を組み合わせて使います。

```powershell
# :! に PowerShell を使う
juart --shell powershell.exe

# :! に Git Bash を使う
juart --shell "C:\Program Files\Git\bin\bash.exe"
```

### 3.2 Cygwin Bash と Mintty

ネイティブ Windows の Python にインストールした `juart` を実行し、Cygwin の Bash を Windows 形式のパスで渡します。

```bash
juart --shell "$(cygpath -w /bin/bash)"
```

- Cygwin の Python は別のプラットフォームとして扱われます。ネイティブ Windows の Python を使ってください。
- `juart` のコマンドに渡すファイル引数は Windows 形式のパスです。`/cygdrive/...` のパスは、先に `cygpath -w` で変換します。
- Cygwin のログインシェルは独自の `PATH` を設定します。プロファイルを読み込まずに起動したシェルでは、そのシェルの `PATH` の先頭に `/usr/bin:/bin` を追加してください。

### 3.3 macOS

```bash
juart --shell /bin/zsh
```

Python と Homebrew のアーキテクチャをそろえます。arm64 の Python には `/opt/homebrew`、x86_64 の Python には `/usr/local` が対応します。ライブラリが見つからない、またはアーキテクチャが合わない場合は、対応する Homebrew で `libftdi` と `libusb` を入れ直してください。

ドライバは、Quartus も JTAG サーバーも介さず、USB 経由でケーブルと直接通信します。ケーブルを同時に使えるプログラムは 1 つだけなので、接続する前にほかの JTAG ツールを終了してください。

ドライバは、ターミナルに渡す受信バイトを 65536 バイトまで保持します。送信が待機している間も、受信は続きます。

### 3.4 WSL

次の 2 つの構成のどちらかを選びます。

1. **WSL から Windows のツールを使う**: ネイティブ Windows の Python と Windows 版 Quartus（`bin64`）を実行します。
2. **WSL 内の Linux を使う**: Linux x64 の Python と Linux 版 Quartus（`linux64`）を使います。USB フォワーディングの設定か、到達できる JTAG サーバーが必要です。
   ```bash
   juart --quartus-root /opt/intelFPGA/quartus --shell /bin/bash
   ```

---

## 4. モード、ステータス行、コマンド

### 4.1 ステータス行

ステータス行は入力行のすぐ上にあり、セッションの現在の状態を表示します。受信データは `[RX]` の行として、`juart` からのメッセージは `[juart]` の行として、その上をスクロールしていきます。

```text
[connected] [buffer] [TRANSMIT] [pending 12 bytes] [log on] [view text]
```

| 項目 | 値 |
| --- | --- |
| 接続状態 | `disconnected`、`connecting`、`connected`、`disconnecting`、`error` |
| 送信モード | `direct`（起動時）または `buffer` |
| 入力コンテキスト | `TRANSMIT`、`COMMAND`、`SHELL` |
| 未送信バイト数 | `buffer` モードのエディタにあるバイト数。0〜4096 |
| 進行状況（処理中のみ表示） | 送信中は `[sending <accepted>/<requested>]`、メモリコマンドの実行中は `[memory busy; Ctrl+C cancels; input discarded]` |
| ログ | `log on` または `log off` |
| 受信の表示形式 | `view text` または `view hex` |

### 4.2 コマンドとキー

どちらのモードでも、`:` を押すとコマンド行が開きます。

| コマンドまたはキー | 動作 |
| --- | --- |
| `:c` / `:connect` | 選択した JTAG UART に接続します。 |
| `:d` / `:disconnect` | JTAG UART を解放します。`juart` は開いたままで、未送信の入力も残ります。 |
| `:r` / `:reconnect` | 切断してから接続し直します。 |
| `:s` / `:status` | 接続状態、モード、未送信バイト数、表示形式、ログ、シェル、直近のエラーを表示します。 |
| `:i` / `:info` | ドライバ、ケーブル、デバイス、インスタンス、状態、ワーカーの情報を表示します。 |
| `:h` / `:help` | コマンドとキー操作の一覧を表示します。 |
| `:q` / `:quit`、`Ctrl+C` | 切断し、ログを止めて終了します。`buffer` の未送信入力は破棄され、そのバイト数が表示されます。メモリコマンドの実行中は、`Ctrl+C` はそのコマンドを中止し、`juart` は動き続けます。 |
| `:direct`、`:buffer` | 送信モードを切り替えます。`:direct` に切り替えるにはエディタが空でなければなりません。先に `Enter` で送信するか、`Esc` で消去します。 |
| `:hex <pairs>` | 空白で区切った 2 桁の 16 進数で、1〜4096 バイトを送信します。何も付け加えません。`buffer` のエディタは空でなければなりません。 |
| `:view text`、`:view hex` | 受信バイトの表示形式を選びます。`text` は、印字可能な ASCII、Tab、CR、LF をそのまま表示し、それ以外のバイトを `\xNN` と表示します。`hex` は大文字の 16 進数 2 桁ずつで表示します。 |
| `:mset <instance> <file>` / `:memeset <instance> <file>` | 既存の `.mif` または `.hex` ファイルをメモリインスタンスに書き込みます（§5.4）。 |
| `:mget <instance> <file>` / `:memget <instance> <file>` | メモリインスタンスを新しい `.mif` または `.hex` ファイルに読み出します（§5.4）。 |
| `:log start <path>` | 新しいファイルに JSONL ログを記録し始めます。空白を含むパスは引用符で囲みます。 |
| `:log stop` | ログを閉じ、最後に書き込んだシーケンス番号を表示します。 |
| `:! <command>`、`:!` | シェルコマンドを 1 つ実行するか、対話シェルを開きます。セッションが切断されている必要があります。 |
| `::` | `direct` モードでは `:` そのものを送信し、`buffer` モードでは挿入します。 |
| `Esc` | コマンド行では入力を取り消します。`buffer` モードではエディタを消去します。 |
| `Backspace`、`Delete`、`Left`、`Right`、`Home`、`End` | `buffer` の行またはコマンド行を編集します。`direct` モードの `Backspace` は `0x08` を送信します。 |
| コマンド行での `Tab`、`Up`、`Down` | コマンド名を補完します。直近 100 件のコマンドから呼び出します。`:!`、`:hex`、`:log`、メモリコマンドは履歴に残りません。 |

### 4.3 `direct` モードと `buffer` モードで送られるバイト

| 入力 | `direct` モード | `buffer` モード |
| --- | --- | --- |
| 印字可能な ASCII（`0x20`〜`0x7E`） | すぐに送信します。`juart` は入力した文字を画面に表示しません。 | カーソル位置に挿入します。最大 4096 バイトです。 |
| `Tab` | `0x09` を送信します。 | `0x09` を挿入します。 |
| `Enter` | CR（`0x0D`）を送信します。 | 編集したバイトだけを送信します。エディタが空なら何も送信しません。 |
| `Backspace` | `0x08` を送信します。 | カーソルの前の 1 文字を削除します。 |
| `Ctrl+D` | `0x04` を送信します。 | 無視します。 |
| CR や LF を送りたいとき | `Enter` で CR、`:hex 0a` で LF を送ります。 | エディタを空にして `:hex 0d` または `:hex 0a` を使います。 |
| ASCII と Tab だけの 1 行を貼り付けたとき | `:` を含め、キー入力と同じように扱います。 | `:` を含め、キー入力と同じように扱います。 |
| 改行やその他の制御バイトを含むテキストを貼り付けたとき | 全体を受け付けません。 | 全体を受け付けません。 |

- 切断中に `buffer` モードで入力したテキストは、エディタに残ります。`:c` のあと、`Enter` を押すと送信されます。
- `buffer` または `:hex` の送信中は、編集、新しい送信、モードの切り替えを、その送信が終わるまで受け付けません。

### 4.4 同梱エコーデザインとバイト `0x04`

バイトの意味は、FPGA に書き込まれたデザインによって決まります。同梱の 2 つのデザインは次のように動作します。

- 受信したバイトを 1 つずつ、そのまま書き戻します。`buffer` モードで `abc` を送ると `61 62 63` が送信され、同じ 3 バイトが返ってきます。
- バイト `0x04` も書き戻しますが、デザインはそのあと停止状態に入り、UART データを読み書きしなくなります。`direct` モードの `Ctrl+D` と `:hex 04` は、どちらもこのバイトを送ります。
- `KEY[1]` を押すと、デザインはエコー動作に戻ります。このときエコーのステートマシンとデザイン内の UART FIFO がリセットされ、FIFO に残っていたバイトは破棄されます。
- `LEDR[9:8]` はステートマシンの値を表示します。`0` が読み取り中、`1` が書き込み中、`2` が停止中です。
- `echo` では、`HEX1` と `HEX0` に最後に受信したバイトが表示されます。`abc` のあとは `63`、`direct` モードで `Enter` を押したあとは `0D` になります。

---

## 5. 操作手順

### 5.1 セッションを保ったまま FPGA を書き換える

`quartus_pgm` など、ほかのツールがケーブルを必要とするときに使う手順です。

1. *（任意）* `:buffer` に切り替えます。エディタの下書きは保持されます。
2. JTAG UART を解放します。
   ```text
   :d
   ```
   ステータス行が `[disconnected]` になります。
3. シェル経由でプログラマを実行します。
   ```text
   :! quartus_pgm -c "USB-Blaster [USB-0]" -m JTAG -o "p;path/to/design.sof"
   ```
   シェルの中では、`Ctrl+C` は実行中のコマンドに届き、`juart` は開いたままです。
4. `juart` は `Shell exited with status 0.` と表示し、モードと下書きを元に戻します。何も送信されません。
5. 接続し直します。
   ```text
   :c
   ```
6. 下書きを送りたいタイミングで `Enter` を押します。

### 5.2 JSONL ログを記録する

1. 新しいファイルにログを記録し始めます。既存のファイルは指定できません。
   ```text
   :log start "logs/run-01.jsonl"
   ```
   ステータス行に `[log on]` と表示されます。
2. UART を使います。ファイルの 1 行が 1 件の JSON レコードで、`timestamp`（UTC、マイクロ秒）、`sequence`、`event`、`driver`、`target`（`cable`、`device`、`instance`）と、イベントごとの項目が入ります。
   - `state`: `state` と `code`。接続状態が変わるたびに、またログの開始時に書き込まれます
   - `tx`: `data`。ドライバが受け付けたバイト列を小文字の 16 進数で表したもの
   - `rx`: `data`。受信したバイト列を小文字の 16 進数で表したもの
   - `send_result`: `requested`、`accepted`、`uncertain`
3. ログを止めます。
   ```text
   :log stop
   ```
   `juart` は `Log stopped: last sequence N, unwritten 0.` と表示します。

> **プライバシー**: `tx` と `rx` には、デバイスと送受信した内容がそのまま入ります。ログファイルは、それを踏まえて保管・共有してください。エディタの下書き、コマンド履歴、シェルコマンドの文字列はログに含まれません。

### 5.3 `:hex` でバイト列をそのまま送る

1. セッションが `[connected]` で、送信中でなく、ステータス行が `pending 0 bytes` になっていることを確認します（エディタは `Esc` で消去できます）。
2. 1〜4096 バイトを送信します。
   ```text
   :hex 61 62 63 0d
   ```
3. *（任意）* `:view hex` にすると、返ってきたバイトが 16 進数で表示されます。

### 5.4 インシステムメモリを読み書きする

`:mget` はメモリインスタンスをファイルに読み出し、`:mset` はファイルをメモリインスタンスに書き込みます。ここでは、同梱の `echo_memory` デザインのインスタンス `DMEM` を例にします。

1. 現在の内容を新しいファイルに読み出します。
   ```text
   :mget DMEM "dumps/before.mif"
   ```
2. 既存のファイルの内容を書き込みます。
   ```text
   :mset DMEM "images/update.mif"
   ```
3. 別の新しいファイルに読み戻し、好みのツールでファイルを比較します。
   ```text
   :mget DMEM "dumps/after.mif"
   ```

**規則**

- ケーブルは 1 本で、そこに FPGA が 1 個だけつながっており、その FPGA が UART のターゲットです。ケーブルやデバイスがそれより多いと、`--cable` や `--device` の指定にかかわらず、コマンドは転送の前に止まります。
- インスタンス名は、ちょうど 1 つのメモリインスタンスに一致させます。ワイルドカード文字は受け付けません。
- ファイル名の末尾は、小文字の `.mif` または `.hex` です。空白を含むパスは引用符で囲みます。相対パスは `juart` を起動したディレクトリが基準で、Windows の Python には Windows 形式のパスを指定します。
- `:mset` は既存のファイルを読み込みます。`juart` は転送を始める前にファイルをコピーするので、あとからファイルを編集しても実行中のコマンドには影響しません。
- `:mget` は、既存のディレクトリに新しいファイルを書き出します。既存のファイルは指定できません。出力先のファイルシステムは、NTFS、ext4、APFS のようにハードリンクに対応している必要があります。
- コマンドは、送信中でないときに実行します。

**UART の扱い**

`juart` は JTAG UART を解放して転送し、UART が接続されていた場合は接続し直します。切断されていたセッションは切断されたままです。モードと `buffer` の下書きは保持され、何も送信されません。再接続の失敗は、メモリコマンドの結果とは別に表示されます。`:s` で状態を確認し、`:c` で接続してください。

**転送中**

- スクリプトの出力はターミナルに表示されます。出力が 1 MiB を超えるか、実行が 120 秒を超えると、コマンドは止まります。
- `Ctrl+C` でコマンドを中止できます。それ以外のキー入力と貼り付けは破棄されます。
- 途中で止まった、または中止した `:mset` は、ファイルの一部だけを書き込んでいることがあります。`juart` は `Memory may be partially modified; read back before retrying. No automatic retry.` と表示します。次に書き込む前に、インスタンスを読み戻してください。

**アカウントごとに 1 つの所有者**

OS アカウントごとに 1 つの `juart` プロセスがハードウェアを保持します。接続中のセッションは切断するまで保持し続けるので、2 つ目の `juart` でメモリコマンドを実行できるのは、1 つ目が切断したあとです。`juart` 0.1.x とほかの JTAG プログラムは、この仕組みの対象外です。メモリコマンドを実行する前にそれらを終了し、アップグレードの前には古い `juart` のセッションをすべて終了してください。

所有状態の記録は、Linux と macOS では `XDG_STATE_HOME/juart`（`XDG_STATE_HOME` が未設定、空、または相対パスのときは `~/.local/state/juart`）、Windows では `%LOCALAPPDATA%\juart` に置かれます。これらのファイルはそのままにしておいてください。`juart` はシステムの一時ディレクトリに作業ファイルを置きます。このディレクトリは、実行ユーザー専用のものか、`/tmp` のようにスティッキービットの付いたものである必要があります。

メモリコマンドの実行中に `juart` が強制終了されると、転送も一緒に止まり、中断したコマンドの記録が残ります。次のセッションでは、古いプロセスがなくなっていれば `:d` で記録が消え、`:c` で接続できます。中断した `:mset` のあとのメモリ内容は不定なので、読み戻して確認してください。

**Linux**

メモリコマンドには、カーネル 5.3 以降と、利用可能な `pidfd_open` および `pidfd_send_signal` が必要です。`juart` は転送を始める前にこれを確認します。

**macOS でのファイルの扱い**

macOS では、`juart` 自身が Quartus の仕様に合わせて入力ファイルを解析し、ダンプを書き出します。

- MIF の `ADDRESS_RADIX` と `DATA_RADIX` の既定値は `HEX` です。`DEC` のデータは符号付きです。
- MIF の `WIDTH` と `DEPTH` は必須で、`WIDTH` はインスタンスの幅と一致していなければなりません。ファイルの `DEPTH` のほうが小さければ残りのワードは 0 になり、大きければ先頭のワードだけが使われます。
- ファイルに書かれていないアドレスは 0 になります。同じアドレスへの代入は、あとのものが優先されます。`[a..b] : v0 v1;` は、値の並びを範囲全体に繰り返します。
- Intel HEX では、各ワードの下位 `WIDTH` ビットが使われ、深さを超えるワードは無視されます。幅が 8 の倍数なら、1 レコードに複数のワードを入れられます。
- それ以外の幅では、HEX のデータレコードに入れられるのは 1 ワードです。複数入ったレコードは受け付けません。
- 入力ファイルは最大 64 MiB、インスタンスは最大 16,777,216 ワード・4,095 ビットです。代入によって書き込まれるワードの合計が 67,108,864 を超えるファイルと、アドレスの数より値の数が多い MIF の範囲指定は受け付けません。
- 全体のダンプが 64 MiB を超える可能性のあるインスタンスは、転送の前に拒否されます。たとえば、32 ビットで 1,398,098 ワードを超える場合や、1 ビットで 3,947,573 ワードを超える場合です。
- SLD バージョン 1 と 2 のメモリノードに対応しています。現行の Quartus が生成するのはバージョン 2 です。バージョン 0 のノードは受け付けず、現行の Quartus でデザインをビルドし直すよう促すメッセージが表示されます。
- DE0-CV では、ドライバは毎秒約 5,000 ワード（32 ビット）を読み出し、約 8,500 ワードを書き込みます。

---

## 6. トラブルシューティング

### 6.1 送信の失敗

| メッセージ | `juart` の動作 | 対処 |
| --- | --- | --- |
| `Send stopped: accepted 0/N, uncertain=False; buffer retained for explicit retry.` | 何も送信せず、エディタの行を残しました。 | `:r` などで接続を直してから `Enter` を押します。 |
| `Send stopped: accepted 0/N, uncertain=False. Retry explicitly: :hex ...` | 何も送信せず、再実行用のコマンドを表示しました。 | 接続を直してから、表示された `:hex` コマンドを実行します。 |
| `Send stopped: accepted A/N, uncertain=... Snapshot: ... Re-enter deliberately; no automatic replay.` | ドライバが `A` バイトを受け付けたか、受け付けたバイト数を確定できませんでした。エディタを消去し、送信内容を表示しました。 | デバイスの状態を確認してから、残りのバイトを自分で入力し直します。 |
| `Transport failed: ...` | ドライバのエラーを受けて接続を閉じ、状態を `error` 経由で `disconnected` にしました。 | ケーブルとボードを確認し、`:s` で状態を見てから `:c` を実行します。 |

### 6.2 接続とドライバのエラー

| メッセージまたは症状 | 原因 | 対処 |
| --- | --- | --- |
| `Quartus requires native Windows x64 or Linux x64 Python and matching libraries.` | `juart` を動かしている Python が、x64 の Windows 版でも x64 の Linux 版でもありません。 | x64 の Python をインストールします。macOS では `macos` ドライバを使います。 |
| `Set --quartus-root or QUARTUS_ROOTDIR to the Quartus installation directory.` | Quartus のディレクトリが設定されていません。 | どちらかに、`bin64` または `linux64` を含むディレクトリを設定します。 |
| `Missing Quartus x64 libraries/tools: ...` | 指定したディレクトリに、§1.1 のファイルがありません。 | 正しいディレクトリを指定し、`--list-drivers` で確認します。 |
| `Unable to connect to the local JTAG server; ...` | Quartus の JTAG サーバーが動いていません。 | 同じ Quartus の `jtagconfig --debug` を実行します。Linux では `jtagd` を起動します。 |
| `Cable unavailable; ...`、`Cable unplugged; ...`、`JTAG board unavailable; ...` | ケーブルまたはボードが外れているか、電源が入っていないか、ドライバや権限が不足しています。 | 電源と配線を確認し、`--list-cables` にケーブルが出ることを確かめてから `:c` を実行します。 |
| `No unique cable; ...`、`Multiple UARTs available; ...`、`No unique UART ...` | 一致するケーブル、デバイス、または JTAG UART が複数あります。 | `--cable`、`--device`、`--instance` を指定します（§2.2）。 |
| `UART is already owned by another program` | ほかのプログラムが JTAG UART を開いています。 | そのプログラムを閉じてから `:c` を実行します。 |
| `UART incompatible with this Quartus library version.` | デザインの JTAG UART と Quartus のライブラリが合っていません。 | デザインをビルドしたのと同じバージョンの Quartus を使います。 |
| `Missing native library ...` または `Cannot load ...`（macOS） | `libftdi` または `libusb` がないか、別のアーキテクチャ向けにビルドされています。 | Python に合った Homebrew で `brew install libftdi libusb` を実行します（§2.1）。 |
| `No unique current cable; use --list-cables and select its exact ID.`（macOS） | USB-Blaster がつながっていないか、複数つながっているか、識別子が古くなっています。 | `--list-cables` を実行し、現在の識別子を指定します。 |
| `USB-Blaster cable is already in use: ...`（macOS） | ほかのプログラムがケーブルを使っています。 | そのプログラムを終了してから `:c` を実行します。 |
| `Unclassified SLD node; nested or incomplete topology is unsupported.`（macOS） | ドライバが受け付けない種類のデバッグノードがデザインに含まれています（§7.1）。 | §7.1 の範囲に収まるデザインを使うか、Windows または Linux で `quartus` ドライバを使います。 |
| `Memory preflight failed: this Python has no Tcl (tkinter) for memory scripts; ...`（macOS） | `juart` を動かしている Python に Tcl がありません。UART は接続されたままです。 | Tcl を含む Python で `juart` をインストールします（§1.3）。 |
| `... has unsupported node version 0; supported versions are 1 and 2 ...`（macOS） | デザインにバージョン 0 のメモリノードが含まれています。 | 現行の Quartus でデザインをビルドし直します。 |
| `... Hardware ownership is busy or uncertain; ...` | ほかの `juart` セッションがハードウェアを保持しているか、中断したメモリコマンドの記録が残っています。 | ほかのセッションを切断します。コマンドが中断したあとなら、`:d` を実行してから `:c` を実行します（§5.4）。 |
| `Cannot confirm release ...` | ワーカープロセスが時間内に終了しませんでした。 | ステータス行が `[disconnected]` になるまで、`:d` を繰り返します。 |

### 6.3 ログのエラー

- **ファイルがすでにある、またはパスが正しくない**: `:log start` は失敗し、UART のセッションはそのまま続きます。新しいファイル名を指定してください。
- **書き込み待ちのレコードが 256 件を超えた、またはディスクエラーが起きた**: `last_written` を含むメッセージが表示されてログが止まり、UART のセッションはそのまま続きます。ディスクの空き容量と権限を確認してから、新しいログファイルで記録し直してください。

---

## 7. 対応構成とテスト済み構成

### 7.1 対応構成

| 項目 | Windows と Linux（`quartus` ドライバ） | macOS（`macos` ドライバ） |
| --- | --- | --- |
| ケーブル | Quartus の `jtagconfig` に表示されるローカルのケーブル | USB-Blaster（USB ID `09fb:6001`〜`09fb:6003`） |
| JTAG チェーン | Quartus がスキャンできるチェーン。FPGA は `--device` で選びます | Intel/Altera のデバイスが 16 個まで。FPGA は `--device` で選びます |
| JTAG UART | 1 セッションにつき 1 つ。インスタンス 0〜255 | 1 セッションにつき 1 つ。インスタンス 0〜255 |
| メモリコマンド | ケーブル 1 本にデバイス 1 個。`quartus_stp` が実行します | ケーブル 1 本にデバイス 1 個。ドライバが実行します |

- macOS ドライバは USB-Blaster II（USB ID `09fb:6010` と `09fb:6810`）を認識しますが、開きません。このケーブルは `--list-cables` に表示されません。
- macOS ドライバが読み取る SLD ハブは、デバイスごとに 1 つです。入れ子になったハブの先のノードはスキャンしません。
- macOS では、チェーン内のすべてのデバイスに SLD ハブがあり、デザインに含められるノードは JTAG UART、Signal Tap、インシステムメモリ、シリアルフラッシュローダー、Virtual JTAG、JTAG-to-Avalon です。それ以外の種類のノードを含むデザインは受け付けません。
- どのプラットフォームでも、JTAG UART はデバイスの SLD ハブの直下にあり、それぞれ固有のインスタンス番号を持ちます。別のノードの下に入れ子になった JTAG UART や、インスタンス番号が重複する JTAG UART は受け付けません。
- メモリコマンドには、ケーブル 1 本とデバイス 1 個の構成が必要です（§5.4）。
- ハードウェアを同時に使える `juart` セッションは、OS アカウントごとに 1 つです。

### 7.2 テスト済み構成

| OS とドライバ | ボード | ケーブル | 確認した内容 |
| --- | --- | --- | --- |
| Windows、`quartus` ドライバ（Quartus 25.1std） | DE0-CV（Cyclone V 5CEBA4F23C7） | USB-Blaster | UART セッション（Cygwin Bash と Mintty のターミナルを含む）、メモリコマンド |
| macOS arm64、`macos` ドライバ | DE0-CV（Cyclone V 5CEBA4F23C7） | USB-Blaster（USB ID `09fb:6001`） | UART エコーと 1 MiB の双方向ストレステスト。2、7、8、32、40 ビットの RAM インスタンスに対する `.mif` と `.hex` でのメモリ読み書き |
| Linux、`quartus` ドライバ | — | — | ユニットテストと CI。実機ではまだ動かしていません |

---

## 8. 開発とテスト

### 8.1 ユニットテストと lint

ソースのチェックアウトで実行します。

```bash
uv sync
uv run juart --version
uv run ruff check src tests
uv run ruff format --check src tests
uv run pytest
uv build
```

`uv sync` は、`uv.lock` で固定された依存関係を、テスト用のツールも含めてインストールします。`uv run juart` はチェックアウトのコードを実行します。`uv build` は wheel とソースアーカイブを `dist/` に出力します。既定のテスト実行には、ボードも Quartus も必要ありません。ハードウェアやビルド成果物を使うテストは、§8.2 の変数で有効にするまでスキップされます。

uv を使わない場合は、仮想環境を作り、チェックアウトを編集可能モードでインストールします。

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e . pytest pytest-asyncio ruff
.venv/bin/python -m pytest
```

### 8.2 明示的に有効にするテスト用変数

| 変数 | 効果 |
| --- | --- |
| `JUART_RUN_HARDWARE=1` | `tests/test_hardware.py` を有効にします。`quartus` ドライバを使い、実機でエコーを確認するテストです（§8.3）。 |
| `JUART_HARDWARE_ROOT` | そのテストで使う Quartus のインストール先。必須です。 |
| `JUART_HARDWARE_CABLE` | そのテストで使うケーブル名。`--list-cables` の表示どおりに指定します。必須です。 |
| `JUART_HARDWARE_DEVICE`、`JUART_HARDWARE_INSTANCE` | そのテストで使うデバイスと JTAG UART インスタンス。既定値は `1` と `0` です。 |
| `JUART_RUN_MACOS_MEMORY=1` | macOS で `tests/test_macos_memory_hardware.py` を有効にします。実機でメモリを往復させるテストです（§8.4）。 |
| `JUART_MACOS_MEMORY_INSTANCE` | そのテストで使うメモリインスタンス名。必須です。 |
| `JUART_MEMORY_GOLDENS` | Quartus が書き出したメモリダンプのディレクトリ。`tests/test_memfile.py` が、自身の出力をこれらのファイルと比較します。 |
| `JUART_TEST_WHEEL`、`JUART_TEST_SDIST` | 1 回の `uv build` で作った wheel とソースアーカイブの絶対パス。`tests/test_installed_package.py` がそれぞれを一時的な環境にインストールし、インストールされたパッケージを検査します。 |
| `JUART_RUN_MACOS_LOADER=1` | macOS で、2 つの Homebrew ライブラリを実際のパスから子プロセスに読み込みます。USB にはアクセスしません。`tests/test_macos_native.py` と `tests/test_installed_package.py` が使います。 |
| `JUART_RUN_MACOS_FIXTURES=1` | macOS で、小さなテスト用ライブラリを `clang` でコンパイルし、読み込みに失敗するライブラリがどう報告されるかを `tests/test_macos_native.py` で確認します。 |

### 8.3 実機エコーテスト

ボードには、同梱の `echo` のように、受信したバイトをすべて返すデザインをあらかじめ書き込んでおきます。このテストはボードに書き込まず、リセットもせず、`0x04` を送信することもありません。

```powershell
# PowerShell: Quartus のディレクトリと、--list-cables で確認したケーブル名を設定する
$env:JUART_RUN_HARDWARE = "1"
$env:JUART_HARDWARE_ROOT = "C:/altera/25.1std/qprogrammer"
$env:JUART_HARDWARE_CABLE = "USB-Blaster [USB-0]"
uv run pytest -q tests/test_hardware.py
# 終わったら変数を解除する
Remove-Item Env:JUART_RUN_HARDWARE
```

### 8.4 macOS メモリ往復テスト

ボードには、同梱の `echo_memory` のように、JTAG UART と書き込み可能なメモリインスタンスを持つデザインをあらかじめ書き込んでおきます。Python には Tcl が必要です（§1.3）。

```bash
JUART_RUN_MACOS_MEMORY=1 JUART_MACOS_MEMORY_INSTANCE=DMEM uv run pytest -q tests/test_macos_memory_hardware.py
```

このテストは、インスタンスを `.mif` と `.hex` のファイルに読み出し、内容を反転したものを書き込み、読み戻して比較します。そのあと元の内容を書き戻して確認します。FPGA には書き込みません。

---

## 9. サードパーティのライセンス表示

- **intel_jtag_uart**: macOS ドライバのモジュール `_macos_usbblaster.py`、`_macos_jtag.py`、`_macos_atlantic.py` は、Tom Verbeure 氏の [intel_jtag_uart](https://github.com/tomverbeure/intel_jtag_uart) を基にしており、MIT License に従って利用しています。著作権表示とライセンス本文は各ファイルに記載しています。
- **同梱 FPGA サンプルのソース**: UART エコーのソースと RAM ラッパーは、提供者の許可を得て再配布しています。元のソースコメントと `fpga/SOURCE_REFERENCES.txt` はそのまま残しています。RAM ラッパーには、Quartus 25.1 に合わせてパラメータと read-during-write モードの調整を加えています。このプロジェクトで作成した Tcl サンプル、ビルド設定、タイミング制約には MIT License を適用します。HDL は Quartus が提供するプリミティブをインスタンス化しますが、その実装、ベンダーのライブラリ、ツール、ドライバ、ビットストリームはこのパッケージに含まれません。また、HDL の同梱が許可されていることは、Altera/Intel のソフトウェアや IP に対する権利を与えるものではありません。全文は [`src/juart/examples/NOTICE`](../src/juart/examples/NOTICE) にあります。
- **juart-cli**: [MIT License](../LICENSE) で公開しています。

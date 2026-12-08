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

macOS では、先に 2 つのライブラリを入れます。`macos` ドライバはバージョン 0.3.0 以降に入っています。

```bash
brew install libftdi libusb
uv tool install "juart-cli>=0.3.0"
```

開発中のバージョンを使う場合は、どのプラットフォームでも `uv tool install git+https://github.com/snowykr/juart-cli` でリポジトリからインストールします。Homebrew 以外の場所にある `libftdi` と `libusb` を使う方法は §2.1 にあります。

ソースのチェックアウトから実行する方法は §8.1 にあります。

### 1.3 メモリコマンドの準備

`:mset` と `:mget` は、`memset.tcl` と `memget.tcl` という 2 つの Tcl スクリプトを実行します。どちらもパッケージに同梱されており、`--hdl-dir` で別のディレクトリを指定しないかぎり、`juart` は同梱のものを使います。

**Windows と Linux** では、`juart` が使う Quartus（§2.1）の `quartus_stp` がスクリプトを実行します。

**macOS** では `juart` の中でスクリプトを実行し、Python が tkinter 経由で提供する Tcl インタプリタを使います。uv が管理する Python には Tcl が入っています。Homebrew の Python では、対応する `python-tk` フォーミュラを入れると使えるようになります。次のコマンドは `PATH` 上の `python3` を調べます。`juart` は、セッションで最初のメモリコマンドを始めるときに自身の Python を調べます。

```bash
python3 -c "import tkinter; tkinter.Tcl()"
```

Tcl のない Python では、UART を解放する前にメモリコマンドが止まり、`Memory preflight failed: Cannot prepare memory operation: this Python has no Tcl (tkinter) for memory scripts; run juart with a Python that includes tkinter, such as a uv-managed Python` と表示されます。`uv tool install --managed-python` でインストールすると、uv が管理する Python が選ばれます。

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

macOS のスクリプトから呼び出せる Quartus のインシステムメモリコマンドは、`get_hardware_names`、`get_device_names`、`get_editable_mem_instances`、`begin_memory_edit`、`end_memory_edit`、`read_content_from_memory`、`write_content_to_memory`、`save_content_from_memory_to_file`、`update_content_to_memory_from_file` です。それぞれ `-timeout` オプションも使えます。`qexit -success` と `qexit -error` も使え、終了ステータスは `quartus_stp` と同じ 0 と 3 です。`package require ::quartus::insystem_memory_edit` は成功し、`post_message` はメッセージを表示します。それ以外の Quartus Tcl パッケージやコマンド、`quartus(version)` などの変数は macOS にはありません。スクリプトは Python に付属する Tcl（Tcl 8.6 または 9.0）で動き、ケーブル名は `--list-cables` が表示する形式になります。

macOS の `begin_memory_edit` は、そのデバイスに対する直近の `get_editable_mem_instances` の結果と異なるインスタンス一覧を受け付けません。データを扱う各コマンドは、転送の直前に対象メモリノードの情報を読み直し、インスタンスが変わっていれば中止します。メモリコマンドの実行中は、FPGA のコンフィグレーションを変えないでください。

どのプラットフォームでも、`juart` はガードを通してスクリプトを起動します。ガードは最初に、ケーブル、デバイス、メモリインスタンスを確認します（§5.4）。スクリプトの中では、`get_hardware_names`、`get_device_names`、`get_editable_mem_instances` は確認済みのケーブル、デバイス、インスタンスだけを返します。`-hardware_name` と `-device_name` はどちらを先に書いてもかまいません。ガードがコマンドを拒否すると、`juart memory guard:` で始まる 1 行が表示されます。スクリプトがエラーを起こすと、`juart memory script error:` に続けて、ファイル名と行番号の入った Tcl のスタックが表示されます。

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
# PowerShell (Windows)。1 行目は、Quartus のツールに PATH が通っていない場合だけ必要
$env:QUARTUS_ROOTDIR = 'C:\altera_lite\25.1std\quartus'
juart --list-drivers
juart --list-cables
```

```bash
# Bash (Linux)。1 行目は、Quartus のツールに PATH が通っていない場合だけ必要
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

Windows と Linux では、`juart` は次の順に調べ、最初に当てはまったものを Quartus のインストール先として使います。

1. `--quartus-root`
2. `QUARTUS_ROOTDIR`
3. `PATH` 上で最初に見つかった `jtagconfig` または `quartus_stp` を含むインストール先

インストール先とは、`bin64`（Windows）または `linux64`（Linux）を含むディレクトリです。その 1 つ上のディレクトリを指定してもかまいません。その場合、`juart` は中の `quartus` または `qprogrammer` サブディレクトリを使います。インストール先が見つからないときは、`Set --quartus-root or QUARTUS_ROOTDIR to the Quartus installation directory; no Quartus installation was found through jtagconfig or quartus_stp on PATH.` と表示されます。macOS では `--quartus-root` はエラーになり、`QUARTUS_ROOTDIR` は無視されます。

macOS ドライバは 2 つのライブラリを読み込みます。既定のパスは次のとおりです。

| Python のアーキテクチャ | libftdi1 | libusb |
| --- | --- | --- |
| arm64 | `/opt/homebrew/opt/libftdi/lib/libftdi1.dylib` | `/opt/homebrew/opt/libusb/lib/libusb-1.0.dylib` |
| x86_64 | `/usr/local/opt/libftdi/lib/libftdi1.dylib` | `/usr/local/opt/libusb/lib/libusb-1.0.dylib` |

別の場所にあるライブラリを使う場合は、`JUART_LIBFTDI` と `JUART_LIBUSB` に 2 つのライブラリファイルの絶対パスを設定します。それぞれの変数が既定のパスを 1 つずつ置き換え、値が空の変数は未設定として扱われます。

準備が整った macOS 環境では、次のように表示されます。

```text
quartus	unavailable	Quartus requires native Windows x64 or Linux x64 Python and matching libraries.
macos	available	libftdi/libusb files found; architecture, permissions and USB ownership are checked in the worker.
```

`available` は、ファイルが存在することを表します。ドライバは、接続するときやケーブルを一覧表示するときに、ライブラリを読み込み、USB の権限を確認します。`--list-cables` には `--connect-timeout` の制限時間が適用されます（§2.4）。ケーブルが 1 本もつながっていない場合、`--list-cables` はステータス 1 で終了し、`No JTAG cables detected.` と表示します。Quartus の `jtagconfig` 自身が失敗を報告した場合は `jtagconfig discovery failed: ...` と表示します。

### 2.2 起動とターゲットの指定

ケーブル、FPGA、JTAG UART がそれぞれ 1 つだけなら、ターゲットのオプションなしで `juart` を起動します。

```bash
juart
```

候補が複数あるとき、`juart` は見つかったものを表示します。たとえば `Several JTAG cables found: <cables>. Select one with --cable.` や `Several JTAG UARTs found: device 1 instance 0, device 1 instance 1. Select one with --device and --instance.` です。この場合はターゲットを指定します。

```bash
juart --cable "USB-Blaster [USB-0]" --device 1 --instance 0
```

- `--cable`: 識別子。`--list-cables` の表示どおりに指定します。
- `--device`: JTAG チェーン内での FPGA の位置。1 から数えます。既定では、JTAG UART を持つ唯一のデバイスが選ばれます。
- `--instance`: JTAG UART のインスタンス番号。0〜255。既定では、唯一のインスタンスが選ばれます。

`--device 0` や `--instance 256` のように範囲外の値を指定した場合、または `--list-drivers`、`--list-cables`、`--copy-examples`、`--macro-file` のいずれか 2 つを同時に指定した場合は、使い方のエラーになります。`juart` は理由を表示し、ステータス 2 で終了します。標準入力または標準出力が端末でない状態で対話セッションを起動した場合も、ステータス 2 で終了します。Windows と Linux では、`jtagconfig` が別のケーブルについて失敗を報告しても、`--cable` で指定したケーブルへの接続には影響しません。

macOS のケーブル識別子は `usbblaster:<pid>:<bus>:<address>:<serial>` という形式です。順に、4 桁の 16 進数で表した USB プロダクト ID、10 進数の USB バス番号とアドレス、シリアル番号の UTF-8 バイト列を 16 進数にしたものです。ケーブルがシリアル番号を返さない場合、最後の項目は `-` になります。ケーブルを挿し直すとバス番号とアドレスが変わることがあるので、識別子は `--list-cables` を実行し直してコピーしてください。現在のどのケーブルにも一致しない識別子を指定すると、`Cable <identifier> is not connected; run --list-cables and select a current ID.` と表示されます。

```bash
juart --cable 'usbblaster:6001:1:2:-' --device 1 --instance 0
```

macOS では、TDO に最も近いデバイスがデバイス 1 です。`--instance` には、JTAG UART が実行時に報告するインスタンス番号を指定します。`--device` を指定しない場合、ドライバはチェーン内のすべてのデバイスをスキャンして JTAG UART を探します。`--device` を指定した場合は、そのデバイスだけをスキャンします。受け付けるチェーンの条件は §7.1 にあります。

Windows と Linux では、次の Quartus ツールでチェーンとノードを詳しく確認できます。

```bash
jtagconfig --debug
```

### 2.3 起動時の動作とワーカープロセス

- **最初の表示**: `juart` は `Type : to enter a command - :h shows help, :q quits.` を表示し、続けて `Load command macros with --macro-file PATH; :macro list shows them.`（`--macro-file` で 1 個以上のマクロを読み込んだ場合は `Loaded N macro(s). Use :macro list, :macro show NAME or :macro run NAME [ARG ...].`）を表示してから接続します。接続に成功すると、選ばれたターゲットが `Connected: cable <cable>, device <device>, instance <instance>.` と表示されます。
- **起動時にボードがない場合**: `juart` は `Connection failed: ...` に続けて原因を表示し、`disconnected` 状態のまま開き続けます。原因を取り除いてから `:c` で接続します。
- **ワーカープロセス**: 各ドライバは、ネイティブライブラリを別のワーカープロセスで読み込みます。ターミナル側のプロセスは読み込みません。UART ワーカーは、独立したセッション（Windows では独立したプロセスグループ）で動きます。そのため、`Ctrl+C` はワーカーではなく `juart` に届きます。macOS と Linux では、ターミナルのウィンドウを閉じたときも同じです。`juart` はそれを受けて、JTAG UART を順に解放します。メモリ用のツールと `jtagconfig` は、ターミナルのプロセスグループで動きます。そのため、これらのシグナルは `juart` と一緒に、メモリ用のツール、`jtagconfig`、メモリスクリプトが起動したプロセスにも届きます。
- **同時に 1 セッション**: OS アカウントごとに 1 つの `juart` プロセスが、ケーブルの検出からワーカーの終了までハードウェアを保持します。2 つ目のセッションには、ハードウェアが使用中であることが表示されます。その 2 つ目のセッションでも、`:d` と `:q` は通常どおり使えます。
- **中断したメモリコマンド**: `juart` プロセスが強制終了されたメモリコマンドは、ハードウェアをふさぐ記録を残します（§5.4）。次のセッションの接続は、`An unreconciled memory journal blocks hardware access.` を含むメッセージで失敗します。`:d` が記録を消して `Recovered an interrupted memory operation; its hardware result is unknown.` と表示し、`:c` で接続します。
- **自動再送なし**: タイムアウト、送信の失敗、再接続のあとで、`juart` が自分から送り直すことはありません。そのときの表示は §6.1 で説明します。
- **終了シグナル**: `SIGTERM`、`SIGHUP`（ターミナルのウィンドウを閉じたとき）、`SIGBREAK`（Windows の `Ctrl+Break`）を受け取ると、`juart` は `:q` と同じ手順で終了します。JTAG UART を解放し、ログを止め、ターミナルを元の状態に戻します。終了ステータスは 128 にシグナル番号を足した値で、`SIGTERM` なら 143、`SIGHUP` なら 129 です。`nohup` のもとでの `SIGHUP` のように、`juart` の起動時に無視する設定になっているシグナルは、無視されたままです。
- **強制終了されたとき**: `juart` プロセスが強制終了されると、macOS と Linux の UART ワーカーは約 5 秒以内に自分で終了し、ケーブルを解放します。Windows のワーカーは、入力が閉じた時点で終了します。
- **macOS でのケーブル出力**: `:d`、`:q`、終了シグナル、メモリコマンドのあとで macOS ドライバがケーブルを閉じるとき、最後に送るコマンドでケーブルの JTAG 出力をオフにします。このコマンドはクロックのエッジを発生させないので、FPGA の JTAG の状態は変わりません。

### 2.4 タイムアウト

| オプション | 制限する対象 | 範囲（秒） | 既定値 | 制限時間に達したとき |
| --- | --- | --- | --- | --- |
| `--connect-timeout SECONDS` | 1 回の接続。ケーブルの検出、ドライバの起動、JTAG UART のオープンを合わせた時間です。`--list-cables` にも適用されます。 | 0.1〜60 | 3 | `juart` は `Connection failed: ...` に続けてタイムアウトを示すメッセージを表示し、`disconnected` 状態のまま開き続けます。 |
| `--write-timeout SECONDS` | 送信時に JTAG UART がデータを受け付けるのを待つ時間。`juart` は、ドライバへの 1 回の書き込みで最大 256 バイトを送ります。`macos` ドライバの書き込みは、先頭から 1 バイト以上が受け付けられた最初の USB 通信のあとで戻ります。受け付けたバイトがあれば、`juart` は残りのバイトを新しい書き込みで送り、制限時間を計り直します。受け付けが 0 バイトの間は、受信のみの通信を含め、制限時間の計測が続きます。`quartus` ドライバの書き込みは、JTAG UART が書き込みの一部または全部を受け付け、続くフラッシュが終わってから戻ります（受け付けが 0 バイトのときはすぐに戻ります）。 | 0.1〜60 | 2 | `juart` は `Send stopped: ...` の行（§6.1）と `Transport failed: ...` を表示し、UART は切断されます。 |
| `--memory-timeout SECONDS` | `:mset` または `:mget` の 1 回の実行。 | 0.1〜3600 | 120 | 転送が止まり、Windows と Linux では `Memory command failed: Quartus memory operation timed out.`、macOS では `Memory command failed: Memory tool operation timed out.` と表示されます。 |

範囲はどちらのドライバでも同じです。範囲外の値や、数値でない値を指定すると、使い方のエラーになり、ステータス 2 で終了します。

---

## 3. ターミナルとシェル

`:!` は、`--shell` で指定したシェルを使います。指定がなければ、Windows では `COMSPEC`、それ以外では `SHELL` を使います。`cmd`、`powershell`、`pwsh`、`sh`、`bash`、`zsh`、`dash`、`ksh`、`fish`、`csh`、`tcsh` には、それぞれのシェルのコマンド実行オプションを使ってコマンドを渡します。macOS と Linux では、それ以外のシェルも使えます。`:!` だけならそのシェルが開き、`:! <command>` は `/bin/sh -c` でコマンドを実行します。Windows で使えるのは、`cmd`、PowerShell、上に挙げた POSIX シェルです。

`juart` は `:status` と `:help` で表示できるように起動時にシェルを解決し、シェルが見つからない、または使えない場合は `:!` を使ったときに報告します。そのときは `Shell unavailable: ...` と表示し、別のシェルを選ぶ方法として `--shell` を示します。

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

Python と Homebrew のアーキテクチャをそろえます。arm64 の Python には `/opt/homebrew`、x86_64 の Python には `/usr/local` が対応します。ライブラリが見つからない、またはアーキテクチャが合わない場合は、対応する Homebrew で `libftdi` と `libusb` を入れ直すか、`JUART_LIBFTDI` と `JUART_LIBUSB` でアーキテクチャの合ったライブラリを指定してください（§2.1）。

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

ステータス行は入力行（送信コンテキストでは `TX>`、コマンドコンテキストでは `:`）のすぐ上にあり、セッションの現在の状態を表示します。受信データは `[RX]` の行として、`juart` からのメッセージは `[juart]` の行として、その上をスクロールしていきます。

テキスト表示では、バイトがどのような区切りで届いても、`juart` は受信データを 1 行ずつ表示します。CR、LF、CRLF は、どれも 1 つの行末として扱います。プロンプトのように行末のないテキストは、新しいデータが 0.1 秒届かなかったとき、4096 バイトに達したとき、`[juart]` のメッセージを表示する直前、表示形式または接続状態が変わったときに表示されます。16 進表示では、1 回の読み出しごとに 1 行を表示します。

```text
[connected] [buffer] [TRANSMIT] [pending 12 bytes] [log on] [view text]
```

| 項目 | 値 |
| --- | --- |
| 接続状態 | `disconnected`、`connecting`、`connected`、`disconnecting`、`error` |
| 送信モード | `direct`（起動時）または `buffer` |
| 入力コンテキスト | `TRANSMIT`、`COMMAND`、`SHELL` |
| 未送信バイト数 | `buffer` モードのエディタにあるバイト数。0〜4096 |
| 進行状況（処理中のみ表示） | 送信中は `[sending <accepted>/<requested>]`、メモリコマンドの実行中は `[memory busy; Ctrl+C cancels; input discarded]`、マクロの実行中は `[macro busy; Ctrl+C cancels; input discarded]`（§5.5） |
| ログ | `log on` または `log off` |
| 受信の表示形式 | `view text` または `view hex` |

### 4.2 コマンドとキー

どちらのモードでも、`:` を押すとコマンド行が開きます。コマンドには、ファイル名を含む印字可能な Unicode を入力または貼り付けでき、Unicode の正規化は行いません。印字可能かどうかは Python の `str.isprintable()` に従い、制御文字、非印字文字、サロゲート、Unicode の行区切り・段落区切り文字は拒否します。貼り付けた Tab はそのまま挿入され、`Tab` キーを押すとコマンド補完が動きます。`direct` と `buffer` モードの UART 入力は、印字可能な ASCII と Tab を受け付けます（§4.3）。

| コマンドまたはキー | 動作 |
| --- | --- |
| `:c` / `:connect` | 選択した JTAG UART に接続します。 |
| `:d` / `:disconnect` | JTAG UART を解放します。`juart` は開いたままで、未送信の入力も残ります。 |
| `:r` / `:reconnect` | 切断してから接続し直します。 |
| `:s` / `:status` | 接続状態、モード、入力コンテキスト、未送信バイト数、進行状況、表示形式、ログ、シェル、直近のエラーを表示します。 |
| `:i` / `:info` | ドライバ、ケーブル、デバイス、インスタンス、状態と、`metadata.<name>` の形のドライバの詳細を、1 行に `key: value` を 1 つずつ表示します。 |
| `:h` / `:help` | コマンドとキー操作の一覧を表示します。 |
| `:q` / `:quit`、`Ctrl+C` | 切断し、ログを止めて終了します。`buffer` の未送信入力は破棄され、そのバイト数が表示されます。メモリコマンドやマクロの実行中は、`Ctrl+C` は中止を要求し、`juart` は動き続けます（§5.4〜5.5）。 |
| `:direct`、`:buffer` | 送信モードを切り替えます。`:direct` に切り替えるにはエディタが空でなければなりません。先に `Enter` で送信するか、`Esc` で消去します。 |
| `:hex <pairs>` | 空白で区切った 2 桁の 16 進数で、1〜4096 バイトを送信します。何も付け加えません。`buffer` のエディタは空でなければなりません。 |
| `:view text`、`:view hex` | 受信バイトの表示形式を選びます。`text` は、印字可能な ASCII、Tab、CR、LF をそのまま表示し、それ以外のバイトを `\xNN` と表示します。`hex` は大文字の 16 進数 2 桁ずつで表示します。 |
| `:mset <instance> <file>` / `:memset <instance> <file>` | 既存の `.mif` または `.hex` ファイルをメモリインスタンスに書き込みます（§5.4）。`:memeset` も使えます。 |
| `:mget <instance> <file>` / `:memget <instance> <file>` | メモリインスタンスを新しい `.mif` または `.hex` ファイルに読み出します（§5.4）。 |
| `:log start <path>` | 新しいファイルに JSONL ログを記録し始め、`Logging to <absolute path>.` と表示します。空白を含むパスは引用符で囲みます。先頭の `~` はホームディレクトリを表します。 |
| `:log stop` | ログを閉じ、最後に書き込んだシーケンス番号を表示します。記録中のログがなければ `Logging is not active.` と表示します。 |
| `:macro list`、`:macro show <name>`、`:macro run <name> [arg ...]` | `--macro-file` で読み込んだマクロの一覧や定義を表示し、または引数を渡して実行します（§5.5）。 |
| `:! <command>`、`:!` | シェルコマンドを 1 つ実行するか、対話シェルを開きます。セッションが切断されている必要があります。 |
| それ以外の名前 | `juart` は `Unknown command: <name>. Use :help for available commands.` と表示します。 |
| `::` | `direct` モードでは `:` そのものを送信し、`buffer` モードでは挿入します。 |
| `Esc` | コマンド行では入力を取り消します。`buffer` モードではエディタを消去します。 |
| `Backspace`、`Delete`、`Left`、`Right`、`Home`、`End` | `buffer` の行またはコマンド行を編集します。`direct` モードの `Backspace` は `0x08` を送信します。 |
| コマンド行での `Tab`、`Up`、`Down` | コマンド名、`:view` と `:log` の引数、`:macro` のサブコマンドとマクロ名を補完します（候補が複数あるときは `Completions: ...` を表示）。直近 100 件の成功したコマンドから呼び出します。`:!`、`:hex`、`:log`、`:macro`、メモリコマンド、失敗したコマンドは履歴に残りません。 |

### 4.3 `direct` モードと `buffer` モードで送られるバイト

| 入力 | `direct` モード | `buffer` モード |
| --- | --- | --- |
| 印字可能な ASCII（`0x20`〜`0x7E`） | すぐに送信します。`juart` は入力した文字を画面に表示しません。 | カーソル位置に挿入します。最大 4096 バイトです。 |
| `Tab` | `0x09` を送信します。 | `0x09` を挿入します。 |
| `Enter` | CR（`0x0D`）を送信します。 | 編集したバイトだけを送信します。エディタが空なら何も送信しません。 |
| `Backspace` | `0x08` を送信します。 | カーソルの前の 1 文字を削除します。 |
| `Ctrl+D` | `0x04` を送信します。 | 無視します。 |
| CR や LF を送りたいとき | `Enter` で CR、`:hex 0a` で LF を送ります。 | エディタを空にして `:hex 0d` または `:hex 0a` を使います。 |
| コマンド行以外での非 ASCII テキスト | 拒否します。UTF-8 には変換しません。 | 拒否します。UTF-8 には変換しません。 |
| 印字可能なテキストと Tab の 1 行を貼り付けたとき | 送信コンテキストでは ASCII と Tab、コマンドコンテキストでは印字可能な Unicode と Tab を受け付けます（§4.2）。 | 送信コンテキストでは ASCII と Tab、コマンドコンテキストでは印字可能な Unicode と Tab を受け付けます（§4.2）。 |
| その時点のコンテキストで無効な文字を含む貼り付け | バイトの送信やエディタ・コンテキストの変更前に、全体を拒否します。 | バイトの送信やエディタ・コンテキストの変更前に、全体を拒否します。 |

`juart` は `:` と `::` によるコンテキストの切り替えも含めて貼り付け全体を先に検証します。たとえば `:macro run load_memory DMEM "images/更新.mif"` の貼り付けはコマンドを開いてファイル名を受け付けますが、`::更新` は送信コンテキストに戻るため全体を拒否します。

- 切断中に `buffer` モードで入力したテキストは、エディタに残ります。`:c` のあと、`Enter` を押すと送信されます。
- `buffer` または `:hex` の送信中は、編集、新しい送信、モードの切り替えを受け付けず、`Busy sending; ...` というメッセージを表示します。送信が終わると、また使えるようになります。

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
   `juart` は `Logging to <absolute path>.` と表示し、ステータス行に `[log on]` と表示されます。
2. UART を使います。ファイルの 1 行が 1 件の JSON レコードで、`timestamp`（UTC、マイクロ秒）、`sequence`、`event`、`driver`、`target`（`cable`、`device`、`instance`）と、イベントごとの項目が入ります。
   - `state`: `state` と `code`。接続状態が変わるたびに、またログの開始時に書き込まれます。失敗のあとの `code` は原因を表します（§6.2）。
   - `tx`: `data`。ドライバが受け付けたバイト列を小文字の 16 進数で表したもの
   - `rx`: `data`。受信したバイト列を小文字の 16 進数で表したもの
   - `send_result`: `requested`、`accepted`、`uncertain`
3. ログを止めます。
   ```text
   :log stop
   ```
   `juart` は `Log stopped: last sequence N, unwritten 0.` と表示します。

`:!` のシェルを実行している間も、ログの記録は続きます。そのシェルで `Ctrl+C` を押しても止まりません。`juart` が終了するときや、終了シグナル（§2.3）を受け取ったときは、最後のレコードまで書き込んでからファイルを閉じます。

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
2. 既存のファイルの内容を書き込みます（`:memset` も同じコマンドです）。
   ```text
   :mset DMEM "images/update.mif"
   ```
3. 別の新しいファイルに読み戻し、好みのツールでファイルを比較します。
   ```text
   :mget DMEM "dumps/after.mif"
   ```

**規則**

- コマンドはセッションのケーブルを使います。`--cable` で指定したケーブルか、セッションが接続したケーブルです。ほかのケーブルがつながっていてもかまいません。どちらもないセッションでは、つながっているケーブルがちょうど 1 本である必要があります。
- FPGA は、そのケーブルのチェーンにある唯一のデバイスです。デバイスがそれより多いと、`--device` の指定にかかわらず、コマンドは転送の前に止まります。
- インスタンス名は、ちょうど 1 つのメモリインスタンスに一致させます。大文字と小文字は区別されます。`*`、`?`、`[`、`]`、`\` の各文字は受け付けません。一致するインスタンスがない、または複数あるときは、見つかったインスタンスの一覧が `index: name (depth x width)` の形でメッセージに表示されます。
- ファイル名の末尾は、小文字の `.mif` または `.hex` です。空白を含むパスは引用符で囲みます。先頭の `~` はホームディレクトリを表します。相対パスは `juart` を起動したディレクトリが基準で、Windows の Python には Windows 形式のパスを指定します。
- `:mset` は既存のファイルを読み込みます。`juart` は転送を始める前にファイルをコピーするので、あとからファイルを編集しても実行中のコマンドには影響しません。
- `:mget` は、既存のディレクトリに新しいファイルを書き出します。既存のファイルは指定できません。出力先のファイルシステムは、NTFS、ext4、APFS のようにハードリンクに対応している必要があります。`juart` は UART を解放する前に、そのディレクトリに `.juart-memory-<random>.probe` と `.juart-memory-<random>.probe-link` を作って削除し、これを確認します。Linux と macOS では、新しいファイルを読み書きできるのは所有者だけです（モード 0600）。
- コマンドは、送信中でないときに実行します。

**UART の扱い**

`juart` は JTAG UART を解放して転送し、UART が接続されていた場合は接続し直します。切断されていたセッションは切断されたままです。モードと `buffer` の下書きは保持され、何も送信されません。再接続の失敗は、メモリコマンドの結果とは別に表示されます。`:s` で状態を確認し、`:c` で接続してください。書き込みのメッセージは `Memory memeset:` で、読み出しのメッセージは `Memory memget:` で始まります。

**転送中**

- スクリプトの出力はターミナルに表示されます。出力が 1 MiB を超えるか、実行が `--memory-timeout` の時間（既定は 120 秒、§2.4）を超えると、コマンドは止まります。
- `Ctrl+C` でコマンドを中止できます。それ以外のキー入力と貼り付けは破棄されます。
- 途中で止まった、または中止した `:mset` は、ファイルの一部だけを書き込んでいることがあります。`juart` は `Memory may be partially modified; read back before retrying. No automatic retry.` と表示します。次に書き込む前に、インスタンスを読み戻してください。

**アカウントごとに 1 つの所有者**

OS アカウントごとに 1 つの `juart` プロセスがハードウェアを保持します。接続中のセッションは切断するまで保持し続けるので、2 つ目の `juart` でメモリコマンドを実行できるのは、1 つ目が切断したあとです。`juart` 0.1.x とほかの JTAG プログラムは、この仕組みの対象外です。メモリコマンドを実行する前にそれらを終了し、アップグレードの前には古い `juart` のセッションをすべて終了してください。

所有状態の記録は、Linux と macOS では `XDG_STATE_HOME/juart`（`XDG_STATE_HOME` が未設定、空、または相対パスのときは `~/.local/state/juart`）、Windows では `%LOCALAPPDATA%\juart` に置かれます。これらのファイルはそのままにしておいてください。`juart` は、このディレクトリと、その上位にあってまだ存在しないディレクトリを、実行ユーザー専用として作成します（Linux と macOS ではモード 0700）。そこまでの経路にあるディレクトリはどれも、ほかのアカウントが置き換えられないものでなければなりません。Linux と macOS では、所有者が自分または root で、所有者だけが書き込めるディレクトリか、`/tmp` のようにスティッキービットの付いたディレクトリです。そうでない場合、`juart` は `Memory state directory ancestry cannot be trusted: ...` に続けて問題のディレクトリを表示します。そのディレクトリの所有者と権限を直すか、`XDG_STATE_HOME`（Windows では `LOCALAPPDATA`）に、自分のアカウントだけが変更できるディレクトリを設定してください。

`juart` はシステムの一時ディレクトリに作業ファイルを置きます。このディレクトリは、実行ユーザー専用のものか、`/tmp` のようにスティッキービットの付いたものである必要があります。

メモリコマンドの実行中に `juart` が強制終了されると、転送も一緒に止まり、中断したコマンドの記録が残ります。次に起動した `juart` セッションの接続は、`An unreconciled memory journal blocks hardware access.` を含むメッセージで失敗し、`--list-cables` も同じエラーを報告します。そのセッションで `:d` を実行すると、古いプロセスがなくなったあとで記録が消え、`Recovered an interrupted memory operation; its hardware result is unknown.` と表示されます。続けて `:c` で接続します。ほかの `juart` プロセスがまだハードウェアを保持している間は、`:d` は `Another juart process holds the hardware; its memory operation record remains.` と表示します。中断した `:mset` のあとのメモリ内容は不定なので、読み戻して確認してください。

**Linux**

メモリコマンドには、カーネル 5.3 以降と、利用可能な `pidfd_open` および `pidfd_send_signal` が必要です。`juart` は転送を始める前にこれを確認します。

**macOS でのファイルの扱い**

macOS では、`juart` 自身が Quartus の仕様に合わせて入力ファイルを解析し、ダンプを書き出します。

- MIF の `ADDRESS_RADIX` と `DATA_RADIX` の既定値は `HEX` です。`DEC` のデータは符号付きです。
- MIF の `WIDTH` と `DEPTH` は必須で、`WIDTH` はインスタンスの幅と一致していなければなりません。ファイルの `DEPTH` のほうが小さければ残りのワードは 0 になり、大きければ先頭のワードだけが使われます。
- ファイルに書かれていないアドレスは 0 になります。同じアドレスへの代入は、あとのものが優先されます。`[a..b] : v0 v1;` は、値の並びを範囲全体に繰り返します。
- Intel HEX では、各ワードの下位 `WIDTH` ビットが使われ、深さを超えるワードは無視されます。幅が 8 の倍数なら、1 レコードに複数のワードを入れられます。`.hex` ファイルの 1 行は、最も長い Intel HEX レコードと同じ 521 文字までです。
- それ以外の幅では、HEX のデータレコードに入れられるのは 1 ワードです。複数入ったレコードは受け付けません。Intel HEX が扱えるワード幅は 2,040 ビットまでで、それより広いインスタンス（4,095 ビットまで）には `.mif` を使います。
- 入力ファイルは最大 64 MiB、インスタンスは最大 16,777,216 ワード・4,095 ビットです。代入によって書き込まれるワードの合計が 67,108,864 を超えるファイルと、アドレスの数より値の数が多い MIF の範囲指定は受け付けません。
- 全体のダンプが 64 MiB を超える可能性のあるインスタンスは、転送の前に拒否されます。たとえば、32 ビットで 1,398,098 ワードを超える場合や、1 ビットで 3,947,573 ワードを超える場合です。
- SLD バージョン 1 と 2 のメモリノードに対応しています。現行の Quartus が生成するのはバージョン 2 です。バージョン 0 のノードは受け付けず、現行の Quartus でデザインをビルドし直すよう促すメッセージが表示されます。
- DE0-CV では、ドライバは毎秒約 5,000 ワード（32 ビット）を読み出し、約 8,500 ワードを書き込みます。

### 5.5 コマンドマクロ

コマンドマクロと Unicode コマンド入力は、バージョン 0.4.0 以降に入っています。

マクロは、位置パラメータを受け取って一連の既存コマンドを順番に実行します。対話セッションを起動するときに TOML ファイルを指定して読み込みます。

```bash
juart --macro-file macros.toml
```

`juart` は接続前にファイルを一度だけ読み込んで検証し、ファイルにマクロが 1 個以上定義されていれば `Loaded N macro(s). Use :macro list, :macro show NAME or :macro run NAME [ARG ...].` を（`macros` が空のときは既定の `--macro-file` の案内を）表示します。マクロは `:macro run` を入力したときだけ実行されます。ファイルを編集したら `--macro-file` を付けて `juart` を起動し直します。`--macro-file` は `--list-drivers`、`--list-cables`、`--copy-examples` と併用できません。

**メモリ書き込みの定義と実行**

次を `macros.toml` として保存します。

```toml
version = 1

[macros.load_memory]
parameters = ["memory", "file"]
steps = [
  { command = "mset", args = [{ param = "memory" }, { param = "file" }] },
  { command = "status", args = [] },
]
```

対象のメモリインスタンスに適した、有効な既存の `images/更新.mif` を用意します（§5.4）。マクロファイルを指定して `juart` を起動したら、定義を確認し、ボードのメモリに書き込むときに実行します。

```text
:macro list
:macro show load_memory
:macro run load_memory DMEM "images/更新.mif"
```

`:macro list` は読み込んだマクロ名を一覧表示します。`:macro show <name>` はパラメータとステップを正規化後のコマンド名で表示します（`mset` と `memset` は `memeset`、パラメータ枠は `{param=<name>}` と表示されます）。`:macro run <name> [arg ...]` は `parameters` の宣言順に引数を割り当てます。宣言したパラメータと同じ個数の引数を渡します。`Tab` で `:macro` のサブコマンドとマクロ名を補完できます。

Windows では、同じ操作を次のように指定できます。

```text
:macro run load_memory DMEM 'C:\FPGA images\更新.mif'
```

コマンド行では、引数全体を一重または二重引用符で囲めます。バックスラッシュはそのまま保持され、バックスラッシュによるエスケープや、引用符付き断片の連結はありません。TOML では、Windows のパスを `'C:\FPGA images\更新.mif'` のような一重引用符のリテラル文字列にするか、二重引用符の文字列でバックスラッシュをエスケープします。マクロ内のパスも含め、相対パスはマクロファイルの場所ではなく `juart` を起動したディレクトリが基準となり、各コマンドのパス規則に従います（§5.4）。

**スキーマと対応するコマンド**

TOML のルートテーブルに指定できるのは `version = 1` と `macros` だけです。各 `[macros.<name>]` テーブルに指定できるのは `parameters`（パラメータ名の配列、または `[]`）と `steps`（ステップテーブルの配列）だけです。各ステップテーブルに指定できるのは `command`（`:` を付けないコマンド名）と `args`（配列）だけです。`args` の各要素は文字列リテラルか `{ param = "<name>" }` だけで、後者は空白や引用符を再解釈せずに、割り当てられた 1 つの文字列を引数全体として渡します。

| ステップのコマンド | `args` の例 |
| --- | --- |
| `connect`、`disconnect`、`reconnect`、`status`、`info`、`help`、`direct`、`buffer` | `[]` |
| `view` | `["text"]` または `["hex"]` |
| `hex` | `["61 62 63 0d"]`（1〜4096 バイト分の 2 桁の組を 1 つの文字列で指定） |
| `log` | `["start", "logs/run.jsonl"]` または `["stop"]` |
| `mset` / `memset` / `memeset` | `["DMEM", "images/update.mif"]` |
| `mget` / `memget` | `["DMEM", "dumps/after.mif"]` |

`c`、`s`、`mset`、`memset` などの別名は正規のコマンド名（`connect`、`status`、`memeset`）に正規化されます。各ステップは対話コマンドと同じ条件を確認します。たとえば、`hex` には接続済みの UART と空の `buffer` エディタ、`log start` には新しい出力ファイル、`mget` には既存ディレクトリ内の新しい `.mif` または `.hex` 出力先が必要です。

- UTF-8 の TOML ファイルは最大 256 KiB で、マクロは 64 個まで定義できます。各マクロは 1〜64 ステップ、パラメータは 16 個までです。リテラルまたは呼び出し時に渡す引数文字列は、それぞれ UTF-8 で最大 16 KiB で、NUL、CR、LF を含めません。
- マクロ名とパラメータ名は `[a-z][a-z0-9_-]{0,31}` に一致させます。パラメータ名は重複させず、宣言したものは少なくとも 1 回は使い、参照する名前は必ず宣言します。
- 未知のフィールド、型の誤り、未知のコマンド、引数の個数の誤りは拒否されます。引数の値には数値や真偽値ではなく TOML の文字列を使います。
- ステップでは上の表にあるコマンドを使います。シェル（`!`）、終了（`quit` または `q`）、入れ子の `macro` ステップは拒否されます。コマンド名は固定の文字列で、パラメータ参照は引数全体を置き換え、ステップはループ、待機、受信内容の照合なしに 1 回ずつ順番に実行されます。

**実行、失敗、中止**

`:macro run` を始めると、`juart` はステップ 1 を実行する前にすべてのパラメータを割り当て、全ステップの引数を検証します。後ろのステップに無効な引数があれば、どのステップも実行せずに止まります。ファイルとハードウェアの確認は各ステップの直前に行うため、前の `mget` ステップが作成したファイルを後ろの `mset` ステップの入力にできます。

ステップは 1 つずつ順番に実行されます。メモリステップは対話の `:mset` や `:mget` と同じハードウェアリース、ガード確認、ファイル準備、後処理、UART の再接続規則に従います（§5.4）。`hex` ステップは、ドライバがすべてのバイトを受け付け終わるまで待ってから次のステップに進みます。FPGA からの受信バイトは待ちません。ステップ、トランスポート操作、後処理のいずれかが失敗するとマクロはそのステップで止まります。完了済みのステップの効果はそのまま残り、受け付けられたバイトは再送されず、中断した `:mset` はファイルの一部だけを書き込んでいることがあります。

マクロの実行中はステータス行に `[macro busy; Ctrl+C cancels; input discarded]` と表示され、受信データは引き続き表示され、`Ctrl+C` 以外のキー入力と貼り付けは破棄されます。`Ctrl+C` は `juart` を終了せずマクロを中止します。実行中のメモリ転送は中止して後処理を行い、それ以外の実行中のステップは現在の処理を完了し、次のステップは開始しません。`buffer` の下書きとカーソル位置は保持されます。終了シグナル（§2.3）は後処理を待ち、UART を切断したままにします。

`juart` は各ステップの開始時に `Macro <name>: step <i>/<n> (<command>).` を、終了時に `Macro <name>: completed.` または `Macro <name> stopped at step <i> (<command>): <reason>.` を表示します。固定のステップ開始通知と完了通知には引数の値を含めませんが、失敗時の `<reason>` には失敗したコマンドのエラーメッセージが含まれるため、ファイルパスなど引数に由来する値が現れることがあります。`:macro` コマンドはコマンド履歴に残りません。

---

## 6. トラブルシューティング

### 6.1 送信と入力のエラー

| メッセージ | `juart` の動作 | 対処 |
| --- | --- | --- |
| `Send stopped: accepted 0/N, uncertain=False; buffer retained for explicit retry.` | 何も送信せず、エディタの行を残しました。 | `:r` などで接続を直してから `Enter` を押します。 |
| `Send stopped: accepted 0/N, uncertain=False; queued direct input discarded.` | `direct` モードで何も送信せず、送信待ちだったキー入力を破棄しました。 | `:r` などで接続を直してから、入力し直します。 |
| `Send stopped: accepted 0/N, uncertain=False. Retry explicitly: :hex ...` | 何も送信せず、再実行用のコマンドを表示しました。 | 接続を直してから、表示された `:hex` コマンドを実行します。 |
| `Send stopped: accepted A/N, uncertain=... Snapshot: ... Re-enter deliberately; no automatic replay.` | ドライバが `A` バイトを受け付けたか、受け付けたバイト数を確定できませんでした。エディタを消去し、送信内容を表示しました。 | デバイスの状態を確認してから、残りのバイトを自分で入力し直します。 |
| `Transport failed: Write made no progress.` | `--write-timeout` の時間内に 1 バイトも受け付けられなかったため、接続を閉じました。 | デザインが JTAG UART を読み出しているか確認してから `:c` を実行します。`--write-timeout` で待ち時間を延ばせます（§2.4）。 |
| `Transport failed: ...` | ドライバのエラーを受けて接続を閉じ、状態を `error` 経由で `disconnected` にしました。 | ケーブルとボードを確認し、`:s` で状態を見てから `:c` を実行します。 |
| `Only printable characters are accepted in commands.` | コマンドの非印字文字を拒否しました。 | 印字可能な文字を使います（§4.2）。 |
| `Paste rejected: use single-line printable characters/Tab in commands without CR/LF.` | コマンドコンテキストで無効な文字があり、貼り付け全体を拒否しました。 | 制御文字、改行、その他の非印字文字を取り除きます。貼り付けた Tab は使えます。 |
| `Only printable ASCII is accepted.`、`Only printable ASCII and Tab are accepted.` | 送信コンテキストで非 ASCII 文字または未対応の制御文字を拒否しました。 | データ入力には ASCII/Tab、任意のバイトには `:hex` を使います。 |
| `Paste rejected: use single-line printable ASCII/Tab without CR/LF.` | `::` の後も含め、送信コンテキストで無効な文字があり、貼り付け全体を拒否しました。 | UART データには ASCII/Tab を使い、印字可能な Unicode のファイル名はコマンド行に入力します。 |

### 6.2 接続とドライバのエラー

| メッセージまたは症状 | 原因 | 対処 |
| --- | --- | --- |
| `Quartus requires native Windows x64 or Linux x64 Python and matching libraries.` | `juart` を動かしている Python が、x64 の Windows 版でも x64 の Linux 版でもありません。 | x64 の Python をインストールします。macOS では `macos` ドライバを使います。 |
| `Set --quartus-root or QUARTUS_ROOTDIR to the Quartus installation directory; ...` | Quartus のディレクトリが設定されておらず、`PATH` にも Quartus の `jtagconfig` や `quartus_stp` がありません。 | どちらかを設定するか、Quartus のツールに `PATH` を通します（§2.1）。 |
| `Missing Quartus x64 libraries/tools: ...` | 指定したディレクトリに、§1.1 のファイルがありません。 | 正しいディレクトリを指定し、`--list-drivers` で確認します。 |
| `Unable to connect to the local JTAG server; ...` | Quartus の JTAG サーバーが動いていません。 | 同じ Quartus の `jtagconfig --debug` を実行します。Linux では `jtagd` を起動します。 |
| `Cable unavailable; ...`、`Cable unplugged; ...`、`JTAG board unavailable; ...` | ケーブルまたはボードが外れているか、電源が入っていないか、ドライバや権限が不足しています。 | 電源と配線を確認し、`--list-cables` にケーブルが出ることを確かめてから `:c` を実行します。 |
| `No JTAG cable found. ...` | ケーブルがつながっていないか、OS のドライバや JTAG サーバーがケーブルを認識していません。macOS では、USB-Blaster II がつながっている場合にその旨がメッセージに入ります（§7.1）。 | ケーブルとそのドライバを確認し、`--list-cables` にケーブルが出ることを確かめてから `:c` を実行します。 |
| `Several JTAG cables found: ... Select one with --cable.` | ケーブルが複数つながっています。メッセージにその一覧が入ります。 | 一覧にある識別子の 1 つを `--cable` で指定します。 |
| `Requested cable ... is unavailable; ...`（Windows、Linux）、`Cable ... is not connected; ...`（macOS） | `--cable` で指定した識別子に一致するケーブルがつながっていません。 | `--list-cables` を実行し、現在の識別子を指定します。 |
| `No JTAG UART found on ...; is the FPGA programmed with a design that contains a JTAG UART?` | FPGA がコンフィグレーションされていないか、現在のデザインに JTAG UART がありません。USB を抜くとボードの電源も切れる場合、SRAM に書き込んだデザインは失われます。 | JTAG UART を含むデザインを書き込むか書き込み直してから（§1.4）、`:c` を実行します。macOS で以前のケーブル ID が接続されていないと表示された場合は、現在の ID を指定して起動し直します（§2.2）。 |
| `Several JTAG UARTs found: ... Select one with --device and --instance.` | チェーンに JTAG UART が複数あります。メッセージに、デバイスとインスタンスの組の一覧が入ります。 | 一覧にある組の 1 つを `--device` と `--instance` で指定します。 |
| `No JTAG UART with instance N on ...`（Windows、Linux）、`No JTAG UART with --instance N on ...`（macOS） | `--instance` で指定した番号の JTAG UART がありません。メッセージに、見つかったものの一覧が入ります。 | 一覧にある番号を指定します。 |
| `No UART matches --device and --instance; ...`、`Multiple cables available; ...`、`Multiple UARTs available; ...` | Quartus のライブラリが、指定した `--cable`、`--device`、`--instance` に対応する JTAG UART を 1 つに決められませんでした。 | 指定した値を `jtagconfig --debug` の表示と見比べます（§2.2）。 |
| `--device N is outside the JTAG chain of M device(s).`（macOS） | `--device` の値が、チェーン内のデバイス数を超えています。 | 1 から M までの位置を指定します。 |
| `Incomplete UART scan at device N: ...`（macOS） | ドライバがそのデバイスの SLD ハブを読み取れませんでした。 | JTAG UART を持つ FPGA の位置を `--device` で指定し、そのデバイスだけをスキャンさせます。 |
| `No JTAG device answered (TDO stuck low); ...` または `(TDO stuck high)`（macOS） | ボードに電源が入っていないか、ケーブルがボードにつながっていません。 | 電源と JTAG の接続を確認してから `:c` を実行します。 |
| `UART is already owned by another program` | ほかのプログラムが JTAG UART を開いています。 | そのプログラムを閉じてから `:c` を実行します。 |
| `UART incompatible with this Quartus library version.` | デザインの JTAG UART と Quartus のライブラリが合っていません。 | デザインをビルドしたのと同じバージョンの Quartus を使います。 |
| `Missing native library ...` または `Cannot load ...`（macOS） | `libftdi` または `libusb` がないか、別のアーキテクチャ向けにビルドされています。 | Python に合った Homebrew で `brew install libftdi libusb` を実行するか、`JUART_LIBFTDI` と `JUART_LIBUSB` を設定します（§2.1）。 |
| `USB-Blaster cable is already in use: ...`（macOS） | ほかのプログラムがケーブルを使っています。 | そのプログラムを終了してから `:c` を実行します。 |
| `macOS worker ended unexpectedly ...`（macOS） | ドライバのワーカープロセスが終了しました。終了ステータスが分かる場合は、メッセージに入ります。 | `:c` を実行すると、新しいワーカーが起動します。 |
| `Connection failed: ... timed out ...` | 接続に `--connect-timeout` より長い時間がかかったか、ドライバが応答しませんでした。 | ケーブルとボードの電源を確認してから `:c` を実行します。`--connect-timeout` で制限時間を延ばせます（§2.4）。 |
| `... Hardware ownership is busy or uncertain; ...` | ほかの `juart` セッションがハードウェアを保持しているか、まだ動いているプロセスのメモリコマンドの記録があります。 | ほかのセッションを切断してから `:c` を実行します。強制終了されたプロセスの記録は、次の起動時か `:d` で消えます（§5.4）。 |
| `Memory state directory ancestry cannot be trusted: ...` | 状態ディレクトリまでの経路に、ほかのアカウントが置き換えられるディレクトリがあります。メッセージにそのディレクトリが入ります。 | そのディレクトリを直すか、§5.4 のとおり `XDG_STATE_HOME`（Windows では `LOCALAPPDATA`）を設定します。 |
| `Cannot confirm release ...`、`Release failed; transport ownership is unconfirmed: ...` | ワーカープロセスが時間内に終了しませんでした。 | ステータス行が `[disconnected]` になるまで、`:d` を繰り返します。 |

ログ（§5.2）では、失敗のあとに書き込まれる `state` レコードの `code` が原因を表します。名前はどちらのドライバでも共通です。

| `code` | 原因 |
| --- | --- |
| `target` | ターゲットの選択。ケーブルや JTAG UART がない、複数ある、識別子に一致するものがない、ドライバが扱えないチェーンや SLD ハブである、といった場合です。 |
| `driver` | ケーブル。使えない、抜けている、OS のドライバや権限で止められている、といった場合です。 |
| `connection` | ボードとの接続。電源が入っていない、JTAG がつながっていない、使用中に接続が切れた、といった場合です。 |
| `contention` | ほかのプログラムがケーブルまたは JTAG UART を使っています。 |
| `library` | ネイティブライブラリやツールがないか、読み込めません。 |
| `server` | Quartus の JTAG サーバーが応答しません（`quartus` ドライバのみ）。 |
| `timeout` | §2.4 の制限時間に達したか、ドライバが時間内に応答しませんでした（受け付けが 0 バイトのままワーカーの期限が切れた `macos` の書き込みも含みます）。ドライバの書き込みが 0 バイトのまま戻ってセッション側の期限に達すると `stalled`、セッション側の生の書き込みタイムアウトは `write_timeout` を記録し、`quartus` で実行中のワーカー呼び出しを書き込み期限が中断した場合は `cancelled`（ワーカーの後処理に失敗した場合は `release`）を記録することがあります。 |

このほかの `code` は、失敗した処理を表します。`discovery`（`jtagconfig` によるスキャン）、`installation`（使える Quartus のディレクトリがない）、`worker`（ワーカープロセスが終了した）、`release`（ハードウェアが使用中、中断したメモリジャーナルによるブロック、または信頼できない状態ディレクトリ）、`release_failed` や `memory_release_failed`（解放を確認できなかった）などです。

### 6.3 ログのエラー

- **ファイルがすでにある、またはパスが正しくない**: `:log start` は、理由の入った `Log command failed: ...` を 1 行表示します。UART のセッションはそのまま続きます。新しいファイル名を指定してください。
- **ログをすでに記録している**: `:log start` は `Log command failed: logging is already active` と表示します。先に `:log stop` を実行してください。
- **書き込み待ちのレコードが 256 件を超えた、またはディスクエラーが起きた**: `last_written` を含むメッセージが表示されてログが止まり、UART のセッションはそのまま続きます。ディスクの空き容量と権限を確認してから、新しいログファイルで記録し直してください。

### 6.4 メモリコマンドのエラー

| メッセージ | 原因 | 対処 |
| --- | --- | --- |
| `Memory preflight failed: ...` | `juart` が UART を解放する前にコマンドを拒否しました。引数の誤り、入力ファイルがない、出力ファイルがすでにある、ディレクトリがハードリンクに対応していない、セッションが処理中である、といった場合です。UART の状態は変わりません。 | メッセージが示す点を直して、コマンドを実行し直します。 |
| `Memory preflight failed: Cannot prepare memory operation: this Python has no Tcl (tkinter) for memory scripts; ...`（macOS） | `juart` を動かしている Python に Tcl がありません。 | Tcl を含む Python で `juart` をインストールします（§1.3）。 |
| `juart memory guard: Memory cable '...' (the session's selected cable) was not found. ...` | セッションのケーブルが、もうつながっていません。メッセージに、見つかったケーブルの一覧が入ります。 | ケーブルをつなぎ直すか、現在の識別子を `--cable` で指定して `juart` を起動します。 |
| `juart memory guard: Memory operations without a selected cable require exactly one hardware cable; ...` | セッションのケーブルが決まっておらず、つながっているケーブルが 0 本または複数です。 | `:c` で接続するか、`--cable` を指定して `juart` を起動します。 |
| `juart memory guard: Memory operations require exactly one device` | ケーブルのチェーンに、デバイスが複数あります。 | デバイスが 1 個だけのチェーンで使います（§7.1）。 |
| `Memory command failed: Memory operations require the sole device (device 1).` | セッションが 1 以外のデバイスを選んでいます。 | デバイスが 1 個だけのチェーンで使います（§7.1）。 |
| `juart memory guard: No editable memory instance is named '...' (names are case-sensitive). ...` | その名前のメモリインスタンスがありません。メッセージに、見つかったインスタンスの一覧が入ります。 | 一覧にある名前を、大文字と小文字もそのとおりに指定します。 |
| `juart memory guard: The design has no editable memory instances; ...` | 書き込まれているデザインに、インシステムで編集できるメモリインスタンスがありません。 | 同梱の `echo_memory` のように、メモリインスタンスを持つデザインを書き込みます。 |
| `juart memory script error: ...` | メモリ用のスクリプトがエラーを起こしました。続けて、ファイル名と行番号の入った Tcl のスタックが表示されます。 | スクリプトを直すか、同梱のスクリプトを使います。 |
| `Memory command failed: ... operation timed out.` | 実行に `--memory-timeout` より長い時間がかかりました。 | 書き込みのあとならインスタンスを読み戻し、制限時間を延ばします（§2.4）。 |
| `Cannot publish memory dump to ...` | メモリは読み出しましたが、指定した名前で出力ファイルを作成できませんでした。 | 新しいファイル名を指定して、`:mget` を実行し直します。 |
| `... has unsupported node version 0; supported versions are 1 and 2 ...`（macOS） | デザインにバージョン 0 のメモリノードが含まれています。 | 現行の Quartus でデザインをビルドし直します。 |
| `HEX line N: line has ... characters; the longest Intel HEX record has 521`（macOS） | `.hex` 入力ファイルに、Intel HEX レコードより長い行があります。 | ファイルを直します。 |
| `Intel HEX cannot hold W-bit words (limit 2040); use .mif`（macOS） | メモリインスタンスの幅が、Intel HEX レコードに収まる最大の 2,040 ビットを超えています。 | 代わりに `.mif` ファイルを使います。 |

---

## 7. 対応構成とテスト済み構成

### 7.1 対応構成

| 項目 | Windows と Linux（`quartus` ドライバ） | macOS（`macos` ドライバ） |
| --- | --- | --- |
| ケーブル | Quartus の `jtagconfig` に表示されるローカルのケーブル | USB-Blaster（USB ID `09fb:6001`〜`09fb:6003`） |
| JTAG チェーン | Quartus がスキャンできるチェーン。FPGA は `--device` で選びます | Intel/Altera のデバイスが 16 個まで。FPGA は `--device` で選びます |
| JTAG UART | 1 セッションにつき 1 つ。インスタンス 0〜255 | 1 セッションにつき 1 つ。インスタンス 0〜255 |
| メモリコマンド | セッションのケーブルを使い、そのチェーンにデバイスが 1 個。`quartus_stp` が実行します | セッションのケーブルを使い、そのチェーンにデバイスが 1 個。ドライバが実行します |

- macOS ドライバは USB-Blaster II（USB ID `09fb:6010` と `09fb:6810`）を認識しますが、開きません。このケーブルは `--list-cables` に表示されません。
- macOS では、チェーン内のデバイスはすべて、命令レジスタが 10 ビットの Intel/Altera デバイスです。
- macOS ドライバが読み取る SLD ハブは、デバイスごとに 1 つです。入れ子になったハブの先のノードはスキャンしません。
- macOS ドライバは JTAG UART のノードを探し、デザインにあるそれ以外の SLD ノードは読み飛ばします。Nios II や Nios V のデバッグモジュール、In-System Sources and Probes、インシステムメモリ、Signal Tap などです。コンフィグレーションされていない FPGA のように SLD ハブのないデバイスには JTAG UART がないので、同じく読み飛ばします。
- macOS では、チェーン内のすべてのデバイスをスキャンします。`--device` を指定した場合は、そのデバイスだけをスキャンします。SLD ハブを読み取れないデバイスがあると、接続は `Incomplete UART scan at device N: ...` で止まります。
- Windows と Linux では、ターゲットの自動選択にはチェーン内のすべてのデバイスが `jtagconfig --nodes` でノード情報を返す必要があります。ノード情報を返さないデバイスがほかにある場合は、`--device` と `--instance` でターゲットを明示します。
- どのプラットフォームでも、JTAG UART はデバイスの SLD ハブの直下にあり、そのデバイスの中で固有のインスタンス番号を持ちます。1 つのデバイスに同じインスタンス番号の JTAG UART が 2 つあると、受け付けません。
- メモリコマンドはセッションのケーブルを使い、そのチェーンにあるデバイスは 1 個でなければなりません（§5.4）。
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
| `JUART_RUN_HARDWARE=1` | `tests/test_hardware.py` のエコーテストを有効にします。実機を使うテストで、どちらのドライバでも動きます（§8.3）。 |
| `JUART_HARDWARE_CABLE` | 実機テストで使うケーブルの識別子。`--list-cables` の表示どおりに指定します。必須です。 |
| `JUART_HARDWARE_ROOT` | 実機テストで使う Quartus のインストール先。`quartus` ドライバでは必須です。 |
| `JUART_HARDWARE_DRIVER` | 実機テストで使うドライバ。`--driver` と同じく、`auto`（既定）、`quartus`、`macos` のいずれかです。 |
| `JUART_HARDWARE_DEVICE`、`JUART_HARDWARE_INSTANCE` | 実機テストで使うデバイスと JTAG UART インスタンス。`quartus` ドライバの既定値は `1` と `0` です。`macos` ドライバは、ケーブル上の唯一の JTAG UART を選びます。 |
| `JUART_RUN_QUARTUS_MEMORY=1` | Windows と Linux で `tests/test_quartus_memory_hardware.py` を有効にします。実機でメモリを往復させるテストです（§8.4）。上の `JUART_HARDWARE_*` 変数を使います。 |
| `JUART_QUARTUS_MEMORY_INSTANCE` | そのテストで使うメモリインスタンス名。必須です。 |
| `JUART_RUN_MACOS_MEMORY=1` | macOS で `tests/test_macos_memory_hardware.py` を有効にします。実機でメモリを往復させるテストです（§8.4）。 |
| `JUART_MACOS_MEMORY_INSTANCE` | そのテストで使うメモリインスタンス名。必須です。 |
| `JUART_MEMORY_GOLDENS` | Quartus が書き出したメモリダンプのディレクトリ。`tests/test_memfile.py` が、自身の出力をこれらのファイルと比較します。 |
| `JUART_TEST_WHEEL`、`JUART_TEST_SDIST` | 1 回の `uv build` で作った wheel とソースアーカイブの絶対パス。`tests/test_installed_package.py` がそれぞれを一時的な環境に `UV_OFFLINE=1` でインストールして検査します。sdist のビルドで Hatchling を使えるようにするには、事前にキャッシュを用意して `JUART_TEST_UV_CACHE_SEED` で渡すか、`UV_OFFLINE=0` を設定します。 |
| `JUART_RUN_MACOS_LOADER=1` | macOS で、2 つの Homebrew ライブラリを実際のパスから子プロセスに読み込みます。USB にはアクセスしません。`tests/test_macos_native.py` と `tests/test_installed_package.py` が使います。 |
| `JUART_RUN_MACOS_FIXTURES=1` | macOS で、小さなテスト用ライブラリを `clang` でコンパイルし、読み込みに失敗するライブラリがどう報告されるかを `tests/test_macos_native.py` で確認します。 |

### 8.3 実機エコーテスト

ボードには、同梱の `echo` のように、受信したバイトをすべて返すデザインをあらかじめ書き込んでおきます。このテストはボードに書き込まず、リセットもせず、`0x04` を送信することもありません。必要な変数が足りない場合、実機テストはスキップされ、足りない変数の名前が表示されます。

```powershell
# PowerShell: Quartus のディレクトリと、--list-cables で確認したケーブル名を設定する
$env:JUART_RUN_HARDWARE = "1"
$env:JUART_HARDWARE_ROOT = "C:/altera/25.1std/qprogrammer"
$env:JUART_HARDWARE_CABLE = "USB-Blaster [USB-0]"
uv run pytest -q tests/test_hardware.py
# 終わったら変数を解除する
Remove-Item Env:JUART_RUN_HARDWARE
```

```bash
# Linux: Quartus のディレクトリと、--list-cables で確認したケーブル名
JUART_RUN_HARDWARE=1 JUART_HARDWARE_ROOT=/opt/intelFPGA/quartus JUART_HARDWARE_CABLE='USB-Blaster [USB-0]' uv run pytest -q tests/test_hardware.py
```

```bash
# macOS: --list-cables で確認したケーブルの識別子
JUART_RUN_HARDWARE=1 JUART_HARDWARE_CABLE='usbblaster:6001:1:2:-' uv run pytest -q tests/test_hardware.py
```

### 8.4 メモリ往復テスト

ボードには、同梱の `echo_memory` のように、JTAG UART と書き込み可能なメモリインスタンスを持つデザインをあらかじめ書き込んでおきます。macOS では、Python に Tcl が必要です（§1.3）。

```bash
# macOS
JUART_RUN_MACOS_MEMORY=1 JUART_MACOS_MEMORY_INSTANCE=DMEM uv run pytest -q tests/test_macos_memory_hardware.py
```

```bash
# Linux。Windows では、同じ変数を $env:NAME = "value" の形で設定する
JUART_RUN_QUARTUS_MEMORY=1 JUART_QUARTUS_MEMORY_INSTANCE=DMEM JUART_HARDWARE_ROOT=/opt/intelFPGA/quartus JUART_HARDWARE_CABLE='USB-Blaster [USB-0]' uv run pytest -q tests/test_quartus_memory_hardware.py
```

どちらのテストも、インスタンスを `.mif` と `.hex` のファイルに読み出し、内容を反転したものを書き込み、読み戻して比較します。そのあと元の内容を書き戻して確認します。FPGA には書き込みません。

---

## 9. サードパーティのライセンス表示

- **intel_jtag_uart**: macOS ドライバのモジュール `_macos_usbblaster.py`、`_macos_jtag.py`、`_macos_atlantic.py` は、Tom Verbeure 氏の [intel_jtag_uart](https://github.com/tomverbeure/intel_jtag_uart) を基にしており、MIT License に従って利用しています。著作権表示とライセンス本文は各ファイルに記載しています。
- **同梱 FPGA サンプルのソース**: UART エコーのソースと RAM ラッパーは、提供者の許可を得て再配布しています。元のソースコメントと `fpga/SOURCE_REFERENCES.txt` はそのまま残しています。RAM ラッパーには、Quartus 25.1 に合わせてパラメータと read-during-write モードの調整を加えています。このプロジェクトで作成した Tcl サンプル、ビルド設定、タイミング制約には MIT License を適用します。HDL は Quartus が提供するプリミティブをインスタンス化しますが、その実装、ベンダーのライブラリ、ツール、ドライバ、ビットストリームはこのパッケージに含まれません。また、HDL の同梱が許可されていることは、Altera/Intel のソフトウェアや IP に対する権利を与えるものではありません。全文は [`src/juart/examples/NOTICE`](../src/juart/examples/NOTICE) にあります。
- **juart-cli**: [MIT License](../LICENSE) で公開しています。

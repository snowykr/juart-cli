[English](user-guide.en.md) | [日本語](user-guide.ja.md) | [한국어](user-guide.ko.md) · [README に戻る](../README.ja.md)

# juart 運用ランブック・ユーザーガイド

`juart-cli`（即時送信・バッファ送信・厳密 HEX 入出力・シェル連携・オプトイン JSONL ログを備えた対話型 JTAG UART ターミナル）の導入、接続、日常運用、障害復旧、実機検証の手順をまとめた運用ランブックです。

---

## 1. 事前確認と環境セットアップ

### 1.1 実行環境の前提チェックリスト

実機接続前に以下を確認してください。

- [ ] **Python 3.12 以上（64-bit）** が導入され、ネイティブライブラリのアーキテクチャと一致している（Quartus: Windows x64 / Linux x64、macOS: arm64 / x86_64 Homebrew）。
- [ ] **[`uv`](https://docs.astral.sh/uv/)**（推奨）または標準の **`pip` + `venv`** が `PATH` 上で利用できる。
- [ ] **Windows/Linux**: **Quartus**（または **Quartus Programmer**）、JTAG サーバー、およびケーブルに対応する OS ドライバがインストール済みである。
- [ ] **macOS**: Python と同じアーキテクチャの Homebrew で `brew install libftdi libusb` を実行済みである。直接 USB にアクセスする権限があり、他の OS ドライバ・ツールがケーブルを占有していない（UART 接続に Quartus・JTAG サーバーは不要）。macOS でメモリコマンドを使う場合は、tkinter 経由の Tcl を含む Python も必要（§1.3）。
- [ ] **FPGA に JTAG UART デザインがすでに書き込まれている**。

> **配布範囲の境界**: `juart-cli` はサンプル Tcl スクリプトと FPGA デザインソースを同梱しますが、Quartus ツール、ベンダーの DLL/共有ライブラリと IP 実装、ケーブル OS ドライバは別途インストールが必要です。macOS の Homebrew ライブラリも別途導入が必要です。wheel/sdist には自前の Python モジュールを含みますが、ネイティブ dylib やビルド済み FPGA ビットストリームは同梱しません。元エンジンの Python フォークパッケージや別の Python バインディングには依存せず、子ワーカー内でのみ標準の `ctypes` を使ってロードします。macOS 統合の記述は現在のソースと新しくビルドしたパッケージが対象で、今回の変更で新しいリリースは公開しません。`juart` は設定済みの FPGA を使用し、FPGA のプログラミングやフラッシュ書き込みを自動実行しません。外部コマンド・Tcl スクリプトはユーザー権限でハードウェア状態を変更でき、サンドボックス化されていません。

### 1.2 インストールとローカル疎通確認

リポジトリルートで実行します。

#### 方法 A: `uv` を使用する場合（推奨）

Python 依存関係は `uv.lock` に固定されています。

```bash
uv sync --dev
uv run juart --help
uv run juart --list-drivers
uv run pytest
uv run ruff check .
```

- 配布可能な wheel / sdist を作成する場合は `uv build` を実行します。

#### 方法 B: `pip` を使用する場合（`uv` を使わない環境）

```powershell
# PowerShell (Windows)
python -m venv .venv
.venv\Scripts\python.exe -m pip install -e .
.venv\Scripts\juart.exe --help
.venv\Scripts\juart.exe --list-drivers
```

```bash
# Bash (Linux / macOS)
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/juart --help
.venv/bin/juart --list-drivers
```

- 開発・テスト用ツールを `pip` で入れる場合: `pip install --group dev -e .`（pip 25.1 以上）または `pip install pytest pytest-asyncio ruff` を実行します。
- `uv` なしで wheel / sdist をビルドする場合: `pip install build && python -m build` を実行します。

> **コマンド呼び出しの読み替え**: `juart` コマンドと `python -m juart` は同一のエントリポイントです。以降のセクションでは `uv run juart ...` で表記していますが、`pip` で構築した場合は `.venv` を有効化（PowerShell: `.venv\Scripts\Activate.ps1` / Linux: `source .venv/bin/activate`）して `juart ...` や `python -m juart ...` を直接実行するか、`.venv\Scripts\juart.exe` / `.venv/bin/juart` を指定してください。

### 1.3 任意: インシステムメモリの環境設定

Windows/Linux では Quartus でメモリコマンドを実行します。macOS では `--driver macos`（macOS のデフォルト）が `:memeset` / `:memget` と別名 `:mset` / `:mget` を Quartus なしでネイティブに実行し、同梱の `memset.tcl` / `memget.tcl`、安全チェック、UART の扱いは Windows/Linux と共通です（SOP 4）。`macos` ドライバでは `--quartus-root` を使用できず、環境の `QUARTUS_ROOTDIR` は無視します。

**macOS の Tcl 要件**: `juart` を実行する Python に tkinter 経由の Tcl が含まれている必要があります。uv が管理する Python（例: ソースチェックアウトでの `uv run juart`）には含まれています。Homebrew の Python を使う場合は、対応する `python-tk` formula を導入する方法もあります。簡単な確認方法:

```bash
python -c "import tkinter; tkinter.Tcl()"
```

Tcl がない場合、メモリコマンドは事前検査で `this Python has no Tcl (tkinter) for memory scripts; run juart with a Python that includes tkinter, such as a uv-managed Python` を表示して失敗し、UART は接続されたままです。

メモリコマンドには互換性のあるメモリ対応 FPGA デザインが必要で、Windows/Linux では別途インストールした Quartus の **`quartus_stp`** も必要です。デフォルトの **`memset.tcl` / `memget.tcl`** はソースツリーの `src/juart/examples/scripts/`、インストール済みパッケージの `juart/examples/scripts/` に同梱されています。過去の講義資料や別途のスクリプト入手は不要です。

```bash
juart
```

`--hdl-dir` は、確認済みのカスタムスクリプトを使う場合の**任意の上書きオプション**です。ネイティブ Windows Python では **Windows ネイティブのパス**を使用します。

```powershell
juart --hdl-dir "C:/my scripts"
```

Cygwin からは Cygwin Python ではなく、**ネイティブ Windows Python** 環境の `juart` 実行ファイルを起動します。カスタムスクリプトのディレクトリを指定する場合のみパスを変換してください。

```bash
juart --hdl-dir "$(cygpath -w /path/to/my-scripts)"
```

macOS では POSIX パスを指定します。

```bash
juart --hdl-dir ~/my-scripts
```

macOS のカスタムスクリプトでも、Quartus のインシステムメモリ用 Tcl コマンド `get_hardware_names`、`get_device_names`、`get_editable_mem_instances`、`begin_memory_edit`、`end_memory_edit`、`read_content_from_memory`、`write_content_to_memory`、`save_content_from_memory_to_file`、`update_content_to_memory_from_file`（`-timeout` オプションを含む）と `qexit -success` / `qexit -error`（`quartus_stp` と同じく終了ステータス 0 / 3）を同じように使えます。macOS で使えるのは、これらのコマンドと、メッセージを出力する `post_message` です。`package require ::quartus::insystem_memory_edit` は成功しますが、その他の Quartus Tcl パッケージやコマンド、`quartus(version)` などの変数はありません。スクリプトは Python に含まれる Tcl（8.6 または 9.0）で動作し、ケーブル名は `--list-cables` が表示する形式です。macOS では、`begin_memory_edit` はそのデバイスで直近に `get_editable_mem_instances` が返した一覧と異なるインスタンスを拒否します。また各データコマンドは、データ転送の直前にそのメモリノードの記述を読み直し（確認したボードで約 50 ms）、編集中にインスタンスが変わっていれば実行しません。メモリコマンドがデータを転送している最中の FPGA 再構成はこの確認の対象外のため、メモリコマンドの実行中は FPGA を再構成しないでください。カスタムスクリプトはユーザー権限で動作する信頼対象のコードである点も変わりません（SOP 4）。

メモリファイルの引数には、**Python を実行する OS のネイティブパス**またはそのプロセスのカレントディレクトリからの相対パスを使用します。Windows Python は `/cygdrive/...` のファイルパスを直接扱えないため、コマンドに入力する前に変換してください。空白を含むファイル名やパスは引用符で囲みます。`--shell` の設定でこのパス規則は変わりません。

### 1.4 同梱 FPGA サンプルのコピーとビルド

このリソースは現在のソースと新しくビルドしたパッケージに含まれます。公開済みの PyPI 0.2.0 には未収録のため、このチェックアウトでは以下の `juart` を `uv run juart` に置き換えてください。

wheel と sdist にはスクリプトと FPGA デザインソースが含まれます。`--copy-examples DIR` は同梱ツリーを**新しいディレクトリ**へコピーして終了し、Quartus のロードやハードウェア接続を必要としません。既存のコピー先は拒否します。サンプルの対象は **DE0-CV、Cyclone V 5CEBA4F23C7** です。`echo` は JTAG UART のバイトエコーを提供し、`echo_memory` は既存のメモリコマンド用インスタンスを追加します。他のボードではデバイスとピン割り当てを合わせる必要があります。

```bash
juart --copy-examples my-examples
cd my-examples/fpga
quartus_sh -t build.tcl echo
# またはメモリ付き UART エコーをビルド:
quartus_sh -t build.tcl echo_memory
```

ビルドには、Cyclone V デバイス対応と必要なベンダー IP を備えた**別途の Quartus インストール**が必要です。`quartus_sh` を `PATH` で利用できるようにしてください。コピーだけならこれらのツールは不要です。接続前に Quartus Programmer で生成された `.sof` を対象ボードへ手動でロードします。コピー・ビルドコマンドはハードウェアのプログラミングやフラッシュ書き込みを自動実行しません。FPGA デザインソースは許可を得て再配布しており、既存の著作権・帰属表示を保持してください。ベンダー IP 実装にはプロジェクトの MIT ライセンスではなく、各ベンダーのライセンスが適用されます。

---

## 2. ターゲット検出と接続手順

### 2.1 ドライバファイル確認とケーブル列挙

デフォルトの `--driver auto` は Darwin では自前の `macos` ドライバ、対応する Windows/Linux では `quartus` を選びます。明示したドライバがプラットフォームと互換でなければエラーになり、代替ドライバへは切り替えません。列挙と接続は同じ選択規則を使います。以下の Windows/Linux のパス例は実際の Quartus インストール先に合わせて読み替えてください。

```powershell
# PowerShell (Windows)
$env:QUARTUS_ROOTDIR = 'C:\altera_lite\25.1std\quartus'
uv run juart --list-drivers
uv run juart --list-cables
```

```bash
# Bash (Linux)
export QUARTUS_ROOTDIR=/opt/intelFPGA/quartus
uv run juart --list-drivers
uv run juart --list-cables
```

```bash
# macOS — Python とアーキテクチャが一致する Homebrew を使用
brew install libftdi libusb
uv run juart --list-drivers
uv run juart --list-cables
```

macOS は既定で以下の絶対パスのライブラリを使用します。別の場所にあるライブラリを使う場合は、環境変数 `JUART_LIBFTDI` と `JUART_LIBUSB` にそれぞれの dylib の絶対パスを指定します。一般の `PATH` / `DYLD` 検索やカレントディレクトリのライブラリで代用しません。

| Python アーキテクチャ | libftdi1 | libusb |
| --- | --- | --- |
| arm64 | `/opt/homebrew/opt/libftdi/lib/libftdi1.dylib` | `/opt/homebrew/opt/libusb/lib/libusb-1.0.dylib` |
| x86_64 | `/usr/local/opt/libftdi/lib/libftdi1.dylib` | `/usr/local/opt/libusb/lib/libusb-1.0.dylib` |

正常時の確認ポイント:
1. `--list-drivers` は `quartus` と `macos` の 2 行を既存のタブ区切りフィールド（ドライバ、利用可否、詳細）で表示します。現在のプラットフォームと必須ファイルのメタデータのみを検査し、ライブラリのロードや USB スキャンは行いません。`auto` は選択規則であり独立した行ではありません。`available` はファイル上の準備状況で、実際のロード・権限・接続の成功を保証しません。macOS の子ワーカーがファイルを再確認してロードし、アーキテクチャと依存ライブラリは OS ローダーが最終検査します。
2. `--list-cables` は共通ロックを取得した隔離ワーカーでハードウェアを検出し、正確な識別子を 1 行ずつ表示します（Windows/Linux は Quartus、macOS は直接 USB）。`--help`、`--version`、`--copy-examples` はネイティブ依存関係なしで実行できます。

### 2.2 起動とターゲット指定

- **ケーブル・デバイス・UART インスタンスが一意な場合**:
  ```powershell
  uv run juart
  ```
- **Windows/Linux の明示指定**（対応する対象から一つを選ぶ場合）:
  ```bash
  uv run juart --cable "USB-Blaster [USB-0]" --device 1 --instance 0
  ```
  - `--cable`: `--list-cables` に表示された正確な文字列。
  - `--device`: JTAG チェーン上の 1 始まりのデバイス番号。
  - `--instance`: 検出で報告された JTAG UART ランタイム ID（`0`〜`255`）。

macOS の正確なケーブル形式は `usbblaster:<pid4hex>:<bus>:<address>:<serialUTF8hex-or-dash>` です。PID は 4 桁の 16 進数、bus/address は 10 進数、serial は UTF-8 バイトの 16 進数（なければ `-`）です。独自に書式を補正せず、現在の `--list-cables` の値をそのまま指定してください。抜き差しで bus/address は変わることがあります。古い識別子は失敗し、順序や serial を頼りに他のデバイスへ自動接続しません。serial がない場合や重複する場合も bus/address の異なるケーブルは区別し、識別タプル全体が重複する場合は拒否します。

macOS の `--device` は正の番号で、TDO に最も近いデバイスが `1` です。`--instance` は実際のランタイム ID `0`〜`255` で、`0` や非連続の値を含みます。HDL で要求した ID・ハブアドレス・一覧の添字ではありません。次のケーブル例は必ず現在の列挙結果に置き換えてください。

```bash
uv run juart --driver macos --cable 'usbblaster:6001:1:2:-' --device 1 --instance 0
```

macOS で指定を省略した場合、一致する対応対象が一意なときだけ選択します。明示指定でも実際の検出による検証を省略しません。`--device` を明示すると、そのデバイスだけをスキャンします。スキャンしたデバイスの不完全なスキャン、曖昧な対象、重複ランタイム ID は拒否します。入れ子の階層は未対応です。実機確認範囲は DE0-CV（5CEBA4F23C7）・USB-Blaster I（serial `91d28408`）・macOS arm64 の構成です（§7.4）。任意のハードウェア・トポロジーへの対応を意味しません。

Windows/Linux で検出が曖昧または不完全な場合は、同じ Quartus インストール内の `jtagconfig` でチェーンを直接確認します。

```bash
jtagconfig --debug
```

### 2.3 起動時の挙動とワーカー分離

- **未接続状態での起動**: 対象デバイスが見つからない場合でも、CLI は `DISCONNECTED` 状態で開いたままになり、コマンド操作・ログ設定・`:!` 実行や後からの `:c`（`:connect`）が行えます。
- **Quartus の分離**: Windows/Linux のベンダー呼び出し（`jtag_client` / `jtag_atlantic`）はすべて専用子プロセス（`_quartus_worker`）で実行し、操作タイムアウト（デフォルト 3 秒）を適用します。受理バイト数を `flush()` 実行**前**に親へ通知するため、flush が詰まっても確認済みの受理証拠を保ちます。
- **macOS の分離**: 自前の専用子ワーカーでのみ `ctypes` により `libftdi1` と `libusb` をロード・保持し、ネイティブ呼び出し・USB 交換・操作に有限の期限を設けます。CLI のプロセスが終了すると、ネイティブ呼び出しが戻らなくてもワーカーは約 5 秒後に自ら終了し、共有リースを解放します。RX/TX を独立に処理し、キュー投入バイト数ではなくハードウェアで確認できた受理済み接頭部だけを報告します。
- **障害と再送**: タイムアウトやワーカー障害では、確認済み受理バイト数と配送不確定を報告し、終了・回収を進めます。部分受理や不確定な残りを再接続後に自動再送しません。ワーカー再起動は FPGA FIFO のリセットではないため、デバイスの状態を別途確認してください。
- **単一対象と所有**: 同じ OS アカウント・状態ディレクトリでは、共通ロックにより一つの `juart` のみがハードウェアを所有します。検出から接続の全期間、ワーカーの終了・回収を確認するまで保持します。macOS は共通ロックの後に元エンジン互換のケーブルロックを取得し、固定 VID と PID/bus/address をキーとします（serial は選択用メタデータのみ）。同じケーブルを使う元エンジンの利用者とも競合を検知します。他のすべてのツールや OS ドライバがこのロックに参加するわけではないため、USB の占有・権限も確認してください。兄弟 UART は同時共有せず、必ず切断・解放完了後に順番に選びます。解放確認前に `:!` シェルは開きません。不正または未整理の既存所有権記録を削除して遮断を回避しないでください。

---

## 3. ターミナル・シェル環境別プレイブック

`:!` で呼び出すシェルの選択（`--shell` / `COMSPEC` / `SHELL`）と Python ランタイムは独立しています。対応シェルは `cmd`, `powershell`, `pwsh`, `sh`, `bash`, `zsh`, `dash`, `ksh`, `fish`, `csh`, `tcsh` です。macOS と Linux ではその他のシェルも使用できます。`:!` だけを入力するとそのシェルが開き、`:! <command>` は `/bin/sh -c` で実行します。

### 3.1 ネイティブ Windows（PowerShell / CMD / Git Bash）

ネイティブ Windows x64 Python と Windows 版 Quartus（`bin64`）を組み合わせて実行します。

```powershell
# :! に PowerShell を明示指定
uv run juart --shell powershell.exe

# :! に Git Bash を明示指定
uv run juart --shell "C:\Program Files\Git\bin\bash.exe"
```

### 3.2 Cygwin Bash および Mintty

**ネイティブ Windows 側**の仮想環境にある `python.exe` を起動し、`cygpath -w` で Cygwin Bash を明示指定します。

```bash
/cygdrive/c/path/to/juart-cli/.venv/Scripts/python.exe -m juart --shell "$(cygpath -w /bin/bash)"
```

- 通常 Cygwin はシェルプロファイル経由で自身の `PATH` を設定します。
- プロファイルなしの検証用シェルでは、そのプロセスの `PATH` の先頭に `/usr/bin:/bin` を追加して Cygwin コマンドが解決されるようにしてください。**Windows のユーザー/システム環境変数 `PATH` は変更しないでください。**
- 検証済み環境: Cygwin Bash、Cygwin PTY、および非表示 Mintty ウィンドウ上でのネイティブ Windows Python（Mintty 検証ではプログラムからのキー入力を使用）。

### 3.3 WSL（Windows Subsystem for Linux）

以下のいずれか一貫したスタックを選び、選択した経路で実機通信を確認してください。

1. **Windows 相互運用（Interop）**: WSL からネイティブ Windows Python（`.venv/Scripts/python.exe`）と Windows 版 Quartus `bin64` を呼び出す。
2. **WSL 内ネイティブ Linux**: Linux x64 Python + Linux 版 Quartus（`linux64`）+ 動作する USB 転送または JTAG サーバー接続を使用する。
   ```bash
   uv run juart --quartus-root /opt/intelFPGA/quartus --shell /bin/bash
   ```

---

## 4. 動作モード・ステータス表示・コマンドリファレンス

### 4.1 ステータスバーの見方

インライン上部のステータス行に現在のセッション状態が常時表示されます。スクロール出力される `[RX]` / `[juart]` ログとは分離されており、編集中の行を壊しません。

```text
[connected] [buffer] [TRANSMIT] [pending 12 bytes] [log on] [view text]
```

| 項目 | 値・意味 |
| --- | --- |
| 接続状態 | `disconnected`, `connecting`, `connected`, `disconnecting`, `error` |
| 送信モード | `direct`（初期モード）または `buffer` |
| 入力コンテキスト | `TRANSMIT`, `COMMAND`, `SHELL` |
| 未送信バイト数 | ローカルバッファに保持中のバイト数（`0`〜`4096`） |
| 送信中バッジ *（送信中のみ）* | `[sending <accepted>/<requested>]` |
| ログ状態 | `log on` または `log off` |
| 受信表示形式 | `view text` または `view hex` |

### 4.2 コマンド・キー操作一覧

どちらの送信モードでも `:` を押すと `COMMAND` 入力に移行します（`Esc` でキャンセルし未送信バッファを復元）。

| コマンド / キー | 動作 |
| --- | --- |
| `:direct`, `:buffer` | 送信モードを切り替え。`:direct` へ戻る前に未送信バッファを送信またはクリアしてください。 |
| `:c` / `:connect` | 対象 UART へ接続します。 |
| `:d` / `:disconnect` | CLI と未送信バッファを保持したまま UART の占有を解放します。 |
| `:r` / `:reconnect` | 切断してから再接続します。 |
| `:s` / `:status` | `shell` や `last_error` を含む詳細ステータスを表示します。 |
| `:i` / `:info` | ドライバ、確定済み `cable` / `device` / `instance`、状態、ワーカー PID を表示します。 |
| `:h` / `:help` | ターミナル内にコマンド・キー一覧を表示します。 |
| `:q` / `:quit`, `Ctrl+C` | UART リソースを解放し、未送信バッファを破棄（バイト数表示）、ログをフラッシュ停止して終了します。メモリ操作中の `Ctrl+C` はプログラムを終了せず、その操作のみ取り消します。 |
| `:hex <pairs>` | 空白区切り 2 桁 HEX（1〜4096 バイト）を CR/LF なしで厳密送信（空バッファかつアイドル接続時のみ）。 |
| `:memset <instance> <filename>` / `:mset <instance> <filename>` | 既存の入力ファイルからメモリへ書き込みます。拡張子は小文字の `.mif` または `.hex`。インスタンス名は完全一致のみで、ワイルドカードは使えません。`:memeset` も使用できます。 |
| `:memget <instance> <filename>` / `:mget <instance> <filename>` | メモリを新規出力ファイルへダンプ/読み戻しします。拡張子は小文字の `.mif` または `.hex`。既存の出力ファイルは拒否します。インスタンス名は完全一致のみで、ワイルドカードは使えません。 |
| `:view text`, `:view hex` | 受信表示を切り替え（`text` は非印字/制御バイトを `\xNN` へエスケープ、`hex` は大文字 16 進表示）。 |
| `:log start <path>` | 新規 JSONL ログファイルを排他作成して記録開始（空白を含むパスは `:log start "path with spaces.jsonl"` のように引用符で囲む）。 |
| `:log stop` | ログをフラッシュして閉じ、最終書き込みシーケンスと未書き込み件数を報告します。 |
| `:! <command>`, `:!` | `DISCONNECTED` 状態で外部コマンド実行または対話シェル起動。終了後に元の編集状態へ戻ります。 |
| `::` | リテラルのコロン（`:`）を送信（`direct`）または挿入（`buffer`）。 |
| `Esc` | `COMMAND` 中はコマンドキャンセル、`buffer` 編集時は未送信行を全消去。 |
| `Backspace`, `Delete`, `←`/`→`, `Home`/`End` | `buffer` / `COMMAND` の編集・移動。`direct` での `Backspace` は `0x08` を送信。 |
| `Tab`, `↑`/`↓` *（`COMMAND` 中）* | コマンド/サブコマンド補完とセッション内履歴（直近 100 件、`:!`/`:hex`/`:log` と別名を含むメモリコマンドは履歴から除外）。 |

### 4.3 厳密なバイト送信ルール（`direct` vs `buffer`）

| 入力 | `[direct]` モード | `[buffer]` モード |
| --- | --- | --- |
| 印字可能 ASCII（`0x20`〜`0x7E`） | 即時送信（ローカル TX エコーはオフ） | カーソル位置へ挿入（最大 4096 バイト） |
| `Tab` | `0x09` を即時送信 | バッファへ挿入（`0x09`） |
| `Enter` | CR（`0x0D`）を即時送信 | 編集済みバイト**のみ**を送信（CR/LF 非付加）。空バッファかつアイドル時は切断中でも無送信。 |
| `Backspace` | `0x08` を即時送信 | カーソル直前の 1 文字を削除 |
| `Ctrl+D` | `0x04` を即時送信 | 無視（エディタ内容を変更しない） |
| 明示的な CR / LF | `Enter` で CR、LF は `:hex 0a` | デバイス側が終端文字を要求する場合は `:hex 0d` または `:hex 0a` を明示送信 |
| 単一行 ASCII/Tab の貼り付け | `:` のコマンド遷移規則に従って処理 | `:` のコマンド遷移規則に従って処理 |
| 複数行・制御文字を含む貼り付け | 全体を一括拒否 | 全体を一括拒否 |

- **切断中のバッファ編集**: `DISCONNECTED` 中に編集したバッファ内容は `:connect` 後も保持され、接続後に改めて `Enter` を押すまで送信されません。
- **送信中ロック**: バッファ送信または HEX 送信の実行中は、送信完了までバッファ編集・新規送信・モード切替がロックされます。

### 4.4 デバイスプロトコル補足（バイトエコーと制御バイトの例）

`juart-cli` は選択したドライバが対応する標準 Intel/Altera JTAG UART IP 構成と通信し、受信バイトの意味は FPGA 側の設計に依存します。macOS は入れ子の階層に対応せず、すべての FPGA デザインとの互換性は保証しません。たとえば、2 桁の 7 セグメント HEX 表示器を備えた典型的なバイトエコーデザインでは次のような挙動になります。
- `direct` モードで `Ctrl+D`（`0x04`）を送ると、FPGA 側アプリケーションが EOT/停止状態に入る場合があります（その場合はボードのリセットボタン、たとえば `KEY[1]` 等でアプリケーションと UART/FIFO をリセットします）。
- `buffer` モードで `abc` を送信すると厳密に `61 62 63` が送られます。7 セグメント表示器が**最後に受信した 1 バイト**のみを表示する設計の場合、文字列全体ではなく `63` が表示され、続けて CR を明示送信（`:hex 0d` または `direct` の `Enter`）すると表示は `0D` に変わります。

---

## 5. 標準運用手順（SOP）

### SOP 1: セッションと下書きを保持したまま FPGA を再書き込みする

`quartus_pgm` などの外部プログラマに JTAG ケーブルを明け渡す標準手順です。

1. *（任意）* `:buffer` モードで未送信データを編集中でも、そのまま保持されます。
2. JTAG UART の占有を解放します。
   ```text
   :d
   ```
   ステータスバーが `[disconnected]` になったことを確認します。
3. シェル連携から外部プログラマを実行します（対話シェルを開く場合は `:!` のみ）。
   ```text
   :! quartus_pgm -c "USB-Blaster [USB-0]" -m JTAG -o "p;path/to/design.sof"
   ```
   子シェル実行中の `Ctrl+C` は `juart` ではなく子プロセスへ送られます。
4. シェル終了メッセージ（`[juart] Shell exited with status 0.`）を確認します。元のモードと未送信バッファは自動復元されますが、**自動再送は行われません**。
5. UART に再接続します。
   ```text
   :c
   ```
6. 送信準備ができたら明示的に `Enter` を押してバッファを送信します。

### SOP 2: 構造化 JSONL 通信ログを取得する

1. **未作成の新しいファイルパス**を指定してログ記録を開始します（既存ファイルの上書きは禁止されており、排他作成 `'x'` で開きます）。
   ```text
   :log start "logs/run-01.jsonl"
   ```
   ステータスバーが `[log on]` になったことを確認します。
2. 通信を実施します。各 JSONL レコードには UTC マイクロ秒 `timestamp`、セッション単調増加 `sequence`、`event`、`driver`、`target`（`cable`, `device`, `instance`）が含まれます。
   - `state`: `state`, `code`（状態遷移および `log_started`）
   - `tx`: `data`（ドライバが受理した送信バイト列の小文字 HEX）
   - `rx`: `data`（受信生バイト列の小文字 HEX）
   - `send_result`: `requested`, `accepted`, `uncertain`
3. ログをフラッシュして閉じます。
   ```text
   :log stop
   ```
   `Log stopped: last sequence N, unwritten 0.` を確認します。

> **機密情報・保持方針**:
> - `tx`/`rx` にはデバイス通信上の機密データが含まれる可能性があるため、ログファイルの保管・削除は運用者側で管理してください。
> - エディタの下書き、コマンド履歴、シェルコマンド本文はログに**記録されません**。
> - `:!`、`:hex`、`:log`、`:memeset` / `:mset`、`:memget` / `:mget` コマンドはセッション内コマンド履歴にも残らず、メモリファイルのパスも履歴には保存されません。

### SOP 3: `:hex` でバイナリフレームを厳密送信する

1. `[connected]`、アイドル状態、`pending 0 bytes` であることを確認します（未送信文字がある場合は `Esc` で消去）。
2. 空白区切りの 2 桁 HEX（1〜4096 バイト）を送信します。
   ```text
   :hex 61 62 63 0d
   ```
3. *（任意）* `:view hex` に切り替えると、応答バイトを ASCII 解釈なしでそのまま確認できます。

### SOP 4: インシステムメモリのダンプ・書き込み・読み戻し

この手順は Windows/Linux の Quartus とネイティブの macOS ドライバの両方に適用します。macOS のメモリツールは隔離された子プロセスで動作し、UART と同じ juart 共通のハードウェアロックを保持します。

**macOS の確認範囲**: USB-Blaster 経由の DE0-CV Cyclone V 5CEBA4F23C7（IDCODE `0x02B050DD`）で実機確認済みです。対象は実行時に変更可能な 2・7・8・32・40 ビット幅の RAM インスタンス、`.mif` と `.hex`、Quartus 25.1std のダンプおよびデザイン自身の UART 読み戻しと照合した全体・部分・オフセット指定の読み書き、カスタム `--hdl-dir` スクリプト、タイムアウト・取り消しからの復旧です。SLD ノードバージョン 1 と 2 のメモリノードに対応します（現行の Quartus はバージョン 2 を生成）。バージョン 0 のメモリノードを含むデザインは、現行の Quartus で再ビルドするよう促すメッセージとともに受け付けません。このボードでの実測速度は、32 ビットワードで読み出し約 5,000 ワード/秒、書き込み約 8,500 ワード/秒です。

Linux と macOS のロック状態は絶対パスの `XDG_STATE_HOME/juart` に保存し、`XDG_STATE_HOME` が未設定・空・相対パスの場合は `~/.local/state/juart` を使用します。Windows では絶対パスの `LOCALAPPDATA` の `juart` サブディレクトリを使用します。既定のルートが無効なら、作業ディレクトリごとにロックを分けず、アクセスを拒否します。

**更新前に旧バージョンのすべての `juart` セッションとワーカーを終了してください。** 旧クライアントや他の JTAG アプリケーションは共通ロックに参加せず、自動検出・停止されません。メモリ操作中は停止したままにしてください。

一時領域の上位パスも保護されている必要があります。他のユーザーが置換できる非 sticky の共有一時ルートは、ネイティブ起動前に拒否します。Linux の `/tmp` のような root または現在のユーザー所有の sticky ディレクトリと、macOS のユーザーごとの非公開 `TMPDIR` は許可します。Windows の一時ルートは非公開である必要があります。OS の一時ディレクトリを適切に設定してください。

書き込みコマンドは非同期 UART 切断前の事前検査で、非公開の `.mif`/`.hex` コピーを作成します。その後に元ファイルを編集・置換しても、取得済みの入力は変わりません。ネイティブツールの解放が不確かな間はコピーを保持し、後処理の確認後に削除します。プロセスの強制終了で非公開の一時ファイルが残る場合がありますが、自動的に再実行されることはありません。信頼したスクリプトや同じユーザー権限の悪意あるコードを制限するサンドボックスではありません。

Linux のメモリ操作には **カーネル 5.3 以降**と利用可能な `pidfd_open` / `pidfd_send_signal` が必要です。非対応カーネルやシステムコールが制限された環境では、ツールを起動する前に拒否します。同じ OS アカウント・状態ディレクトリでは、プロセス間の共通ロックにより一つの `juart` のみがハードウェアを所有します。UART 接続はワーカーの終了・回収までロックを保持するため、別の CLI によるメモリ操作は切断後に実行してください。

同梱のメモリ専用スクリプト、または確認済みのカスタムメモリ専用スクリプトを使用する場合、これらのコマンドは FPGA のプログラミングやフラッシュ書き込みを要求せず、**ロード済みのデザイン内のメモリ**へアクセスします。外部 Tcl は**サンドボックス化されておらず**、ユーザー権限でハードウェアのプログラミング・フラッシュ書き込みや他のツール実行が可能です。対象の検査は任意の Tcl 動作までは制限しないため、使用前にスクリプトを確認し、信頼できるものだけを使用してください。これらのコマンドは**セッションで選択したケーブル**を使用します。ケーブルを選択していない場合は、接続されているケーブルがちょうど 1 本である必要があります。デバイスは**そのケーブルのチェーン上で唯一のデバイス**である必要があり、さらに**完全一致するメモリインスタンス名が一意**である必要があります。選択したケーブルが見つからない場合、選択なしで複数のケーブルがある場合、複数のデバイスがある場合、重複または存在しないインスタンスは拒否します。`--device` を指定しても、複数デバイスのチェーンは許可されません。UART インスタンス番号ではなくメモリインスタンス名を使用し、ワイルドカードは使わないでください。

1. §1.3 の設定を完了します。実際のインスタンス名を確認し（以下の `RAM_A` は例）、既存の入力ファイルと出力先ディレクトリを用意してください。拡張子は小文字の `.mif` または `.hex` である必要があります（`.MIF` / `.HEX` は不可）。
2. UART 送信が終了するまで待ちます。送信中のメモリコマンドはキューに入らず、拒否されます。
3. 現在のメモリを**新しいファイル名**でダンプします。
   ```text
   :memget RAM_A "memory dumps/before.mif"
   ```
4. **既存の**入力ファイルの内容を書き込みます。
   ```text
   :memeset RAM_A "memory images/update.mif"
   ```
5. 別の**新しいファイル名**で読み戻し、適切な外部ツールでファイルを確認・比較します。
   ```text
   :mget RAM_A "memory dumps/after.mif"
   ```
   `:mset` は `:memeset` の別名、`:mget` は `:memget` の別名です。既存の出力ファイル名は拒否されるため、新しい名前を選んでください。

各操作では、UART が接続中なら `juart` が自動切断します。**操作前に接続しており、かつ子プロセスの終了と回収が確認された場合にのみ**再接続し、メモリ操作が失敗した場合にもこの規則を適用します。最初から切断中だった場合は切断状態を維持します。プロセスの後処理を確認できない場合は自動再接続しません。再接続の失敗はメモリ操作の結果とは**別に**報告します。`:s` で状態を確認し、原因を解決してから `:c` で復旧してください。送信モード、未送信バッファ、カーソルは保持され、**UART データの自動送信は行いません**。

Windows/Linux では、CLI が強制終了すると、OS の保護機能がメモリツールを終了します（Windows は Job 内のプロセスツリー、Linux は直接実行したネイティブツール）。中断した操作の記録がある場合、同じ OS アカウントで新しい `juart` によるデバイス検索・接続を遮断します。`:d` でプロセスの解放を確認して記録を整理し、`:c` で再接続してください。解放を確認できなければ遮断を続けるため、所有権ファイルを削除して回避しないでください。記録の整理はメモリ内容の完全性を保証せず、操作の再実行も行いません。他のベンダーアプリケーションや別ユーザーの操作まで制御する機能ではありません。macOS では、メモリ操作中の所有はメモリツールの子プロセスが保持する juart 共通のハードウェアロックが担い、ツールの起動前に操作の記録を残します。CLI のプロセスが終了すると、標準入力のパイプが閉じた時点でメモリツールもすぐに終了し、共有リースが解放されます。その後は残った記録が新しい `juart` によるデバイス検索・接続を遮断し、`:d` が中断した操作のハードウェア上の結果は不明であると通知した時点で解除されます。続けて `:c` で再接続し、メモリを読み戻して内容を確認してから使ってください。別の `juart` プロセスがまだハードウェアを保持している間は、`:d` はそのプロセスの記録を残したまま、その旨を通知します。

ツール出力は端末制御文字を安全に表示しながらリアルタイムに出力します。**stdout/stderr 合計 1 MiB の上限**と **120 秒のタイムアウト**があり、上限超過やタイムアウトでは操作を失敗としてプロセスを後処理します。操作中の `Ctrl+C` はプログラムを終了せず、メモリ操作を取り消します。その間の他のキー入力や貼り付けは破棄し、後から再送しません。書き込みの失敗・取り消し時はメモリが一部変更されている可能性があるため、再試行前に読み戻して確認してください。自動再試行はしません。macOS ではタイムアウトや取り消しの際にメモリツールの子プロセスを停止し、上記の規則に従って UART の対象を復元します。ネイティブのダンプツールには、指定された共有出力ディレクトリの一時パスではなく非公開の一時領域を渡します。解放確認後、出力先ファイルシステム上の開いた一時ファイル記述子を通してコピーし、既存ファイルを置き換えずに公開します。ディレクトリへの書き込み権限を持つ他のユーザーが公開後に項目を変更することまでは防ぎません。ダンプ保存には NTFS・ext4 などハードリンク対応のファイルシステムが必要で、非対応の場合は出力先を上書きせず失敗します。汎用の `:!` シェル連携も、従来どおり切断中のみ使用できる規則で引き続き利用できます。

**メモリファイルの扱い**: macOS では `juart` が Quartus と同じレイアウトでダンプを書き出し、入力ファイルも自身で解釈して Quartus の挙動に合わせます。

- MIF の `ADDRESS_RADIX` / `DATA_RADIX` の既定値は `HEX` です。`DEC` は符号付きとして扱います。
- MIF の `WIDTH` と `DEPTH` は必須で、`WIDTH` はインスタンスと一致する必要があります。ファイルの `DEPTH` が小さい場合、残りのワードは 0 になり、大きい場合は先頭のワードだけを使います。
- 記述のないアドレスは 0 になり、同じアドレスへの代入は後のものが優先されます。`[a..b] : v0 v1;` は値の並びを範囲内で繰り返します。
- Intel HEX は各ワードの下位 `WIDTH` ビットを使い、深さを超えるワードは無視します。幅が 8 の倍数なら、1 レコードに複数ワードを含められます。
- 幅が 8 の倍数でない場合、複数ワードを含む HEX データレコードは macOS では受け付けません。Quartus がこのようなレコードを一貫して解釈しないためです。
- macOS が解釈する入力ファイルは 64 MiB 以下で、インスタンスは 16,777,216 ワード・4,096 ビット以下です。代入ごとに書き込むワード数をすべて数え、重なる代入も含めます。代入が書き込むワードの合計が 67,108,864 を超えるファイルは、後の代入が前の値を繰り返す場合でも受け付けません。アドレス数より値の多い MIF 範囲も受け付けません。
- ダンプ全体が 64 MiB を超えうるインスタンスに対しては、macOS はデータ転送の前にすべてのメモリコマンドを拒否します。たとえば 32 ビットワードで 1,398,098 個、1 ビットワードで 3,947,573 個を超える場合です。カスタムスクリプトが書いたものを含め、64 MiB を超えるダンプは公開しません。

---

## 6. 障害復旧・トラブルシューティング表

### 6.1 送信・配送エラー時の挙動と対処

| 結果区分 | `juart` の挙動 | オペレーターの対応 |
| --- | --- | --- |
| **0 バイト受理確定の失敗**（`accepted=0`, `uncertain=False`） | テキストバッファを保持（`:hex` の場合は再実行用コマンドを表示）。 | 接続や機器状態を復旧（`:r`）したうえで、明示的に `Enter` または `:hex` を再実行する。 |
| **部分受理または配送不確定**（`accepted > 0` または `uncertain=True`） | エディタをクリアし、`send_result` を記録して `accepted/requested` と復元用 `Snapshot: ...` を表示。 | 重複コマンド送信を防ぐため**自動再送は行われません**。デバイス状態を確認してから手動で再入力する。 |
| **書き込みハング / タイムアウト** | 該当ドライバのワーカーを終了・回収し、`ERROR` を経て `DISCONNECTED` へ遷移。既知の受理バイト数を報告。 | ケーブルとボード状態を確認し、`:s` / `:i` で状況を確認後 `:c` で再接続する。 |

### 6.2 接続・ドライバ・検出エラー診断表

| 症状 / エラーコード | 主な原因 | 復旧手順 |
| --- | --- | --- |
| `architecture` — ランタイム/ライブラリ不一致 | Quartus は Windows/Linux x64 が必要。macOS は Python と Homebrew dylib の 64-bit アーキテクチャが一致する必要がある。 | Quartus は対応するネイティブ x64 Python を使用。macOS は arm64 または x86_64 Python と同じアーキテクチャの Homebrew ライブラリを導入。 |
| Quartus `installation` / `library` — `bin64` / `linux64` ファイル不足 | `QUARTUS_ROOTDIR` / `--quartus-root` 未設定またはパス誤り。 | `bin64/`（Windows）または `linux64/`（Linux）を含むルートを指定し、`--list-drivers` で確認する。 |
| Quartus `server`（エラー `-1`） / `discovery` 失敗 | JTAG サーバー未起動、OS ドライバ不足、権限不足。 | 同一 Quartus の `jtagconfig --debug` を実行し、`jtagd` / Windows ドライバ / Linux udev 権限を確認する。 |
| Quartus `target`（`-2`, `-7`, `-8`、スキャン不完全、階層ノード） | ケーブルや UART が複数存在、ノード検出不完全、または番号誤り。 | `juart --list-cables` と `jtagconfig --debug` を確認し、`--cable`・`--device`・`--instance` を明示指定する。 |
| `driver`（`-3`, `-4`） / `connection`（`-5`） | ケーブル抜線、ボード電源オフ、USB 切断。 | 電源・ケーブル接続を確認し、`--list-cables` で再確認後に `:c`。 |
| `contention`（エラー `-6`） | 他ツール（`nios2-terminal`、Quartus Programmer、別の `juart` 等）が UART を占有中（取得可能時は所有者名を表示）。 | 競合ツールを終了または切断してから `:c`。 |
| Quartus `library`（エラー `-9`） | FPGA の UART IP と Quartus ライブラリバージョンの非互換。 | FPGA デザインと互換のある Quartus インストールを指定する。 |
| `release` — ワーカー解放未確認 | 該当ドライバの子プロセスの終了・回収を確認できない。 | 外部プログラマを起動する前に、状態が `DISCONNECTED` になるまで `:d` を再試行する。 |

macOS の追加診断:

| 症状 | 確認・復旧 |
| --- | --- |
| ライブラリ不足・ロード失敗・依存関係またはアーキテクチャのエラー | §2.1 の二つの絶対パスと Python/Homebrew のアーキテクチャを確認し、`brew install libftdi libusb` で導入します。ファイル確認の成功は OS ローダーの依存関係検査の成功ではありません。 |
| USB 権限・ドライバ競合・所有権エラー | 直接 USB にアクセスする権限を確認し、ケーブルを占有する OS ドライバや他ツールを解放します。他の `juart` や元エンジン利用者の所有を先に終了してください。ロックファイル削除で回避しないでください。 |
| 抜線・古いケーブル ID | 接続を復旧し、`--list-cables` の現在の識別子で起動し直します。検証構成では USB 抜線でボードの電源も失われるため、再接続だけで SRAM デザインが残るとは想定せず、識別を再確認して既知のイメージを復元します。順序や serial による自動代替や、不確定データの再送は行いません。 |
| 曖昧な対象・不完全なスキャン・入れ子の階層・重複ランタイム ID | 対応する単一対象を確認してください。`--device` を明示するとそのデバイスだけをスキャンし、そのデバイスの安全検証は省略しません。入れ子の階層は未対応です。 |
| `--quartus-root` の拒否 | `macos` ドライバは Quartus を使用しません。オプションを外して起動してください。環境の `QUARTUS_ROOTDIR` は無視します。 |
| メモリの事前検査で `this Python has no Tcl (tkinter) for memory scripts; …` | `juart` を実行する Python に Tcl（tkinter）がありません。UART は接続されたままです。uv が管理する Python（Tcl を含む。例: ソースチェックアウトでの `uv run juart`）で `juart` を実行するか、tkinter を含む Python（対応する `python-tk` formula を入れた Homebrew の Python など）を使用し、`python -c "import tkinter; tkinter.Tcl()"` で確認してください。 |
| バージョン 0 のメモリノードの拒否 | デザインにバージョン 0 の SLD メモリノードが含まれています（対応はバージョン 1 と 2）。現行の Quartus（バージョン 2 を生成）でデザインを再ビルドしてください。 |

### 6.3 ログ関連エラー

- **ファイル既存・不正パス**: `:log start` は UART セッションに影響を与えずにエラーを返します。新しいファイル名を指定してください（空白を含む場合は引用符で囲みます）。
- **キュー溢れ（未確認レコード 256 件超過）または書き込み失敗**: `last_written` を含むエラーを表示してログ記録のみ停止し、UART 通信は継続します。ディスク空き容量・権限を確認し、必要なら別ファイル名で再開してください。

---

## 7. 検証・実機受け入れテスト手順

### 7.1 ハードウェア非依存テスト

コマンド解析、フェイク通信を用いたセッション制御、ネイティブ ABI フィクスチャ、ワーカーのタイムアウト回収、ログ、端末入力、CLI パッケージング、シェル連携を実機なしで検証します（テスト用フェイクは `tests/` 内に限定）。

```bash
# uv を使用する場合
uv run pytest
uv run ruff check .

# pip を使用する場合（開発ツール導入済みの .venv 有効化後）
pytest
ruff check .
```

任意で `JUART_MEMORY_GOLDENS=<dir>` を設定すると、`tests/test_memfile.py` が Quartus が書き出した元のダンプファイルと比較します。未設定の場合はそのファイル比較だけがスキップされ、組み込みの Quartus ダンプのハッシュ照合は常に実行されます。

### 7.2 オプトイン実機 FPGA エコー受け入れテスト

以下は既存の Windows/Linux Quartus 経路です。macOS 統合バックエンドの別途の実機確認と制限は §7.4 を参照してください。macOS キャンペーンには別途の承認・ボードの識別確認・ハッシュを記録した復旧可能な SRAM イメージが必要で、フラッシュ書き込みと、`Ctrl+D`・HEX・ランダムバイナリを含むすべての経路での `0x04` 送信を禁止します。一般製品としての `Ctrl+D` → `0x04` の動作と上記の警告は維持します。部分送信・取り消し・ワーカー終了・抜線後には FPGA FIFO にデータが残る可能性があるため、その後の対象ノードの厳密エコー・再送防止比較前に記録済みの正常 SRAM 状態を復元する必要があります。元エンジンの過去の結果は由来の記録であり、この統合の認証ではありません。注入 USB エラーも実際の抜線・再接続の証拠とは区別します。

> **前提**: 接続された FPGA に、受信バイトをそのまま返す JTAG UART バイトエコー（ループバック）デザインが**すでにロード済み**であること。本テストはボードへの書き込み・リセット・フラッシュを一切行わず、`0x04`（EOT）を停止バイトとして扱うデザインでも動作を止めないよう `0x04` は送信しません。`JUART_RUN_HARDWARE=1` を設定しない限り自動的にスキップされます。

```powershell
# PowerShell — 実際の Quartus ルートと --list-cables のケーブル名を設定
$env:JUART_RUN_HARDWARE = "1"
$env:JUART_HARDWARE_ROOT = "C:/altera/25.1std/qprogrammer"
$env:JUART_HARDWARE_CABLE = "USB-Blaster [USB-0]"
# 任意の上書き（デフォルト: device=1, instance=0）
# $env:JUART_HARDWARE_DEVICE = "1"
# $env:JUART_HARDWARE_INSTANCE = "0"

uv run pytest -q tests/test_hardware.py
# pip 環境（uv なし）の場合:
# .venv\Scripts\python.exe -m pytest -q tests/test_hardware.py

# 完了後はオプトイン変数を解除
Remove-Item Env:JUART_RUN_HARDWARE
```

テスト通過後、同じインストール先で対話起動できます。

```powershell
uv run juart --quartus-root C:/altera/25.1std/qprogrammer
```

### 7.3 実機検証済みベースライン

以下は既存 Quartus 経路の過去の基準線であり、新 macOS 統合の実機認証ではありません。Cyclone V **`5CEBA4F23C7`** + **USB-Blaster** + **Quartus Programmer 25.1** にて以下を確認済みです。

- [x] `direct` モードの即時エコーおよび明示的 `Enter`（`0x0D`）エコー
- [x] `0` / `3` / `63` / `64` / `65` / `256` / `4096` バイトの厳密な `buffer` 送信（空バッファ時は無送信、末尾制御バイトなし）
- [x] 生バイナリ `:hex` エコー（`00 01 08 09 0a 0d 1b 3a 7f 80 fe ff`）と JSONL の `tx`/`rx` 一致
- [x] `:d` によるリソース解放、外部トランスポートでの独立取得、未送信入力を保持した `:connect` 再接続
- [x] 外部プログラマによる揮発性 SRAM 再書き込みをまたいだ未送信入力の保持（自動再送なし）
- [x] Mintty 上のネイティブ Windows Python からの実機エコー通信

### 7.4 macOS 統合バックエンドの実機確認範囲

**DE0-CV（Cyclone V 5CEBA4F23C7）・USB-Blaster I（serial `91d28408`）・macOS arm64** で、インストール済みの自前バックエンドを確認しました。任意のボード・ケーブル・JTAG/Atlantic トポロジーの対応や、入れ子の階層の対応を意味しません。

- 既知の `echo` / `echo_memory` SRAM イメージで 65,536 バイトの厳密エコーが PASS。フロー制御付きフィクスチャでは 1 MiB の厳密エコーを **実測 600.5 秒**で完了しました。これは今回の測定値であり速度保証ではありません。ストレス時の観測はホストのリング・クレジットと実際のエンジン戻り値で、FPGA 内部のテレメトリではありません。
- 接続・解放を **105 回**（スモーク 5 回、単一ノード 50 回、兄弟 UART を解放後に順次選択する 50 回）確認しました。受信を排出しない場合のタイムアウト、取り消し、ワーカー強制終了と回収・解放も確認し、影響を受けたノードの次の厳密比較前には既知の SRAM 状態を復元しました。
- オペレータによる実際の抜線でケーブルの列挙結果からの消失を観測しました。抜線は**プローブ間**であり、この構成では USB ケーブルがボードにも給電するため、**USB 切断とボード電源喪失の複合事象**でした。ボード通電を保った USB 単独障害や、ネイティブ write 実行中の抜線を実証したものではありません。
- 再接続後に再列挙と IDCODE **`02b050dd`** の再確認を行い、ハッシュ記録済みの `echo_memory` を揮発性 SRAM に復元しました。新しいタグ付き **65,536 バイトの厳密エコーは PASS** でした。これは復元後の比較結果であり、障害前の不明な受理バイト数を確定するものではありません。

証拠は `dist/physical-unplug-result.json`、`dist/physical-programming.jsonl`、`dist/physical-echo.jsonl`、`dist/physical-stress-attempt2.json`、`dist/physical-cycles-summary.json`、`dist/physical-faults.jsonl` に記録されています。元エンジンの過去の結果は由来の記録に留まります。**この限定された UART 実装範囲の最終アーキテクチャ・QA・受け入れレビューは合格しました。** リリース済み・特定バージョン収録済みという主張ではありません。

### 7.5 オプトインの macOS メモリ往復テスト

> **前提**: macOS 上で Tcl を含む Python（§1.3）を使用し、JTAG UART と実行時に変更可能なメモリインスタンスを持つデザイン（例: `echo_memory`）が FPGA に**すでにロード済み**であること。FPGA のプログラミングは行わず、最後に元のメモリ内容を復元します。`JUART_RUN_MACOS_MEMORY=1` を設定しない限りスキップされます。

```bash
JUART_RUN_MACOS_MEMORY=1 JUART_MACOS_MEMORY_INSTANCE=<name> uv run pytest -q tests/test_macos_memory_hardware.py
```

実際の UART を使う Session 経由で memget により `.mif` と `.hex` を読み出し、全ワードを反転した内容を書き込んで読み戻し、比較したあと、元の内容を復元して確認します。

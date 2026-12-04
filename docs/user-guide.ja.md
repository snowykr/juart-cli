[English](user-guide.en.md) | [日本語](user-guide.ja.md) | [한국어](user-guide.ko.md) · [README に戻る](../README.ja.md)

# juart 運用ランブック・ユーザーガイド

`juart-cli`（即時送信・バッファ送信・厳密 HEX 入出力・シェル連携・オプトイン JSONL ログを備えた対話型 JTAG UART ターミナル）の導入、接続、日常運用、障害復旧、実機検証の手順をまとめた運用ランブックです。

---

## 1. 事前確認と環境セットアップ

### 1.1 実行環境の前提チェックリスト

実機接続前に以下を確認してください。

- [ ] **Python 3.12 以上（64-bit）** が導入されており、使用する Quartus ネイティブライブラリのアーキテクチャ（Windows x64 または Linux x64）と一致している。
- [ ] **[`uv`](https://docs.astral.sh/uv/)**（推奨）または標準の **`pip` + `venv`** が `PATH` 上で利用できる。
- [ ] **Quartus**（または **Quartus Programmer**）、JTAG サーバー、およびケーブルに対応する OS ドライバがインストール済みである。
- [ ] **FPGA に JTAG UART デザインがすでに書き込まれている**。

> **配布範囲の境界**: `juart-cli` はサンプル Tcl スクリプトと FPGA デザインソースを同梱しますが、Quartus ツール、ベンダーの DLL/共有ライブラリと IP 実装、ケーブル OS ドライバは別途インストールが必要です。Python パッケージにはビルド済み FPGA ビットストリームは含まれません。`juart` は設定済みの FPGA を使用し、FPGA のプログラミングやフラッシュ書き込みを自動実行しません。外部コマンド・Tcl スクリプトはユーザー権限でハードウェア状態を変更でき、サンドボックス化されていません。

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
# Bash (Linux)
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/juart --help
.venv/bin/juart --list-drivers
```

- 開発・テスト用ツールを `pip` で入れる場合: `pip install --group dev -e .`（pip 25.1 以上）または `pip install pytest pytest-asyncio ruff` を実行します。
- `uv` なしで wheel / sdist をビルドする場合: `pip install build && python -m build` を実行します。

> **コマンド呼び出しの読み替え**: `juart` コマンドと `python -m juart` は同一のエントリポイントです。以降のセクションでは `uv run juart ...` で表記していますが、`pip` で構築した場合は `.venv` を有効化（PowerShell: `.venv\Scripts\Activate.ps1` / Linux: `source .venv/bin/activate`）して `juart ...` や `python -m juart ...` を直接実行するか、`.venv\Scripts\juart.exe` / `.venv/bin/juart` を指定してください。

### 1.3 任意: インシステムメモリの環境設定

メモリコマンドには、別途インストールした Quartus の **`quartus_stp`** と、互換性のあるメモリ対応 FPGA デザインが必要です。デフォルトの **`memset.tcl` / `memget.tcl`** はソースツリーの `src/juart/examples/scripts/`、インストール済みパッケージの `juart/examples/scripts/` に同梱されています。過去の講義資料や別途のスクリプト入手は不要です。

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

### 2.1 ベンダーファイル確認とケーブル列挙

以下のパス例は実際の Quartus インストール先に合わせて読み替えてください。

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

正常時の確認ポイント:
1. `--list-drivers` が `quartus	available	...` を出力すること（UI プロセスへネイティブライブラリをロードせず、`bin64` / `linux64` の必須ファイルのみ検査します）。
2. `--list-cables` が検出されたローカル JTAG ケーブルの正確な識別子を 1 行ずつ出力すること。

### 2.2 起動とターゲット指定

- **ケーブル・デバイス・UART インスタンスが一意な場合**:
  ```powershell
  uv run juart --quartus-root $env:QUARTUS_ROOTDIR
  ```
- **明示指定が必要な場合**（複数ケーブル/デバイス/インスタンスがある、またはノード検出が不完全な場合）:
  ```bash
  uv run juart --cable "USB-Blaster [USB-0]" --device 1 --instance 0
  ```
  - `--cable`: `--list-cables` に表示された正確な文字列。
  - `--device`: JTAG チェーン上の 1 始まりのデバイス番号（先頭は `1`）。
  - `--instance`: ベンダー検出による JTAG UART インスタンス番号（`0`〜`255`）。

検出が曖昧または不完全な場合は、同じ Quartus インストール内の `jtagconfig` でチェーンを直接確認します。

```bash
jtagconfig --debug
```

### 2.3 起動時の挙動とワーカー分離

- **未接続状態での起動**: 対象デバイスが見つからない場合でも、CLI は `DISCONNECTED` 状態で開いたままになり、コマンド操作・ログ設定・`:!` 実行や後からの `:c`（`:connect`）が行えます。
- **サブプロセス分離**: ベンダー呼び出し（`jtag_client` / `jtag_atlantic`）はすべて専用子プロセス（`_quartus_worker`）内で実行され、操作タイムアウト（デフォルト 3 秒）で上限管理されます。
- **タイムアウト時の安全性**: 読み書きがタイムアウトするとワーカープロセスを強制終了・回収して OS リソースを解放し、配送不確定を報告します。ベンダーライブラリが受理したバイト数は `flush()` 実行**前**に親プロセスへ通知されるため、flush が詰まっても既知の受理バイト数は失われません。

---

## 3. ターミナル・シェル環境別プレイブック

`:!` で呼び出すシェルの選択（`--shell` / `COMSPEC` / `SHELL`）と Python ランタイムは独立しています。対応シェルは `cmd`, `powershell`, `pwsh`, `sh`, `bash`, `zsh`, `dash`, `ksh`, `fish` です。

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
| `:memeset <instance> <filename>` / `:mset <instance> <filename>` | 既存の入力ファイルからメモリへ書き込みます。拡張子は小文字の `.mif` または `.hex`。インスタンス名は完全一致のみで、ワイルドカードは使えません。 |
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

`juart-cli` は標準の Intel/Altera JTAG UART IP を備えた任意の FPGA デザインと通信でき、受信バイトの意味は FPGA 側の設計に依存します。たとえば、2 桁の 7 セグメント HEX 表示器を備えた典型的なバイトエコーデザインでは次のような挙動になります。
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

Linux のロック状態は絶対パスの `XDG_STATE_HOME/juart` に保存し、`XDG_STATE_HOME` が未設定・空・相対パスの場合は `~/.local/state/juart` を使用します。Windows では絶対パスの `LOCALAPPDATA` の `juart` サブディレクトリを使用します。既定のルートが無効なら、作業ディレクトリごとにロックを分けず、アクセスを拒否します。

**更新前に旧バージョンのすべての `juart` セッションとワーカーを終了してください。** 旧クライアントや他の JTAG アプリケーションは共通ロックに参加せず、自動検出・停止されません。メモリ操作中は停止したままにしてください。

一時領域の上位パスも保護されている必要があります。他のユーザーが置換できる非 sticky の共有一時ルートは、ネイティブ起動前に拒否します。Linux の `/tmp` のような root または現在のユーザー所有の sticky ディレクトリは許可します。Windows の一時ルートは非公開である必要があります。OS の一時ディレクトリを適切に設定してください。

書き込みコマンドは非同期 UART 切断前の事前検査で、非公開の `.mif`/`.hex` コピーを作成します。その後に元ファイルを編集・置換しても、取得済みの入力は変わりません。ネイティブツールの解放が不確かな間はコピーを保持し、後処理の確認後に削除します。プロセスの強制終了で非公開の一時ファイルが残る場合がありますが、自動的に再実行されることはありません。信頼したスクリプトや同じユーザー権限の悪意あるコードを制限するサンドボックスではありません。

Linux のメモリ操作には **カーネル 5.3 以降**と利用可能な `pidfd_open` / `pidfd_send_signal` が必要です。非対応カーネルやシステムコールが制限された環境では、ツールを起動する前に拒否します。同じ OS アカウント・状態ディレクトリでは、プロセス間の共通ロックにより一つの `juart` のみがハードウェアを所有します。UART 接続はワーカーの終了・回収までロックを保持するため、別の CLI によるメモリ操作は切断後に実行してください。

同梱のメモリ専用スクリプト、または確認済みのカスタムメモリ専用スクリプトを使用する場合、これらのコマンドは FPGA のプログラミングやフラッシュ書き込みを要求せず、**ロード済みのデザイン内のメモリ**へアクセスします。外部 Tcl は**サンドボックス化されておらず**、ユーザー権限でハードウェアのプログラミング・フラッシュ書き込みや他のツール実行が可能です。対象の検査は任意の Tcl 動作までは制限しないため、使用前にスクリプトを確認し、信頼できるものだけを使用してください。安全に特定できる**単一ケーブル・単一デバイスが現在の UART ターゲットと一致**し、さらに**完全一致するメモリインスタンス名が一意**である必要があります。曖昧な対象、複数の対象、重複または存在しないインスタンスは拒否します。`--cable` / `--device` を指定しても、安全でない複数対象構成は許可されません。UART インスタンス番号ではなくメモリインスタンス名を使用し、ワイルドカードは使わないでください。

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

CLI が強制終了すると、OS の保護機能がメモリツールを終了します（Windows は Job 内のプロセスツリー、Linux は直接実行したネイティブツール）。中断した操作の記録がある場合、同じ OS アカウントで新しい `juart` によるデバイス検索・接続を遮断します。`:d` でプロセスの解放を確認して記録を整理し、`:c` で再接続してください。解放を確認できなければ遮断を続けるため、所有権ファイルを削除して回避しないでください。記録の整理はメモリ内容の完全性を保証せず、操作の再実行も行いません。他のベンダーアプリケーションや別ユーザーの操作まで制御する機能ではありません。

ツール出力は端末制御文字を安全に表示しながらリアルタイムに出力します。**stdout/stderr 合計 1 MiB の上限**と **120 秒のタイムアウト**があり、上限超過やタイムアウトでは操作を失敗としてプロセスを後処理します。操作中の `Ctrl+C` はプログラムを終了せず、メモリ操作を取り消します。その間の他のキー入力や貼り付けは破棄し、後から再送しません。書き込みの失敗・取り消し時はメモリが一部変更されている可能性があるため、再試行前に読み戻して確認してください。自動再試行はしません。ネイティブのダンプツールには、指定された共有出力ディレクトリの一時パスではなく非公開の一時領域を渡します。解放確認後、出力先ファイルシステム上の開いた一時ファイル記述子を通してコピーし、既存ファイルを置き換えずに公開します。ディレクトリへの書き込み権限を持つ他のユーザーが公開後に項目を変更することまでは防ぎません。ダンプ保存には NTFS・ext4 などハードリンク対応のファイルシステムが必要で、非対応の場合は出力先を上書きせず失敗します。汎用の `:!` シェル連携も、従来どおり切断中のみ使用できる規則で引き続き利用できます。

---

## 6. 障害復旧・トラブルシューティング表

### 6.1 送信・配送エラー時の挙動と対処

| 結果区分 | `juart` の挙動 | オペレーターの対応 |
| --- | --- | --- |
| **0 バイト受理確定の失敗**（`accepted=0`, `uncertain=False`） | テキストバッファを保持（`:hex` の場合は再実行用コマンドを表示）。 | 接続や機器状態を復旧（`:r`）したうえで、明示的に `Enter` または `:hex` を再実行する。 |
| **部分受理または配送不確定**（`accepted > 0` または `uncertain=True`） | エディタをクリアし、`send_result` を記録して `accepted/requested` と復元用 `Snapshot: ...` を表示。 | 重複コマンド送信を防ぐため**自動再送は行われません**。デバイス状態を確認してから手動で再入力する。 |
| **書き込みハング / タイムアウト** | Quartus ワーカーを強制終了・回収し、`ERROR` を経て `DISCONNECTED` へ遷移。既知の受理バイト数を報告。 | ケーブルとボード状態を確認し、`:s` / `:i` で状況を確認後 `:c` で再接続する。 |

### 6.2 接続・ドライバ・検出エラー診断表

| 症状 / エラーコード | 主な原因 | 復旧手順 |
| --- | --- | --- |
| `architecture` — Windows x64 / Linux x64 Python が必要 | 32-bit Python、ARM/macOS、またはアーキテクチャ不一致。 | Quartus ライブラリと一致するネイティブ x64 Python に切り替える。 |
| `installation` / `library` — `bin64` / `linux64` ファイル不足 | `QUARTUS_ROOTDIR` / `--quartus-root` 未設定またはパス誤り。 | `bin64/`（Windows）または `linux64/`（Linux）を含むルートを指定し、`--list-drivers` で確認する。 |
| `server`（エラー `-1`） / `discovery` 失敗 | JTAG サーバー未起動、OS ドライバ不足、権限不足。 | 同一 Quartus の `jtagconfig --debug` を実行し、`jtagd` / Windows ドライバ / Linux udev 権限を確認する。 |
| `target`（`-2`, `-7`, `-8`、スキャン不完全、階層ノード） | ケーブルや UART が複数存在、ノード検出不完全、または番号誤り。 | `juart --list-cables` と `jtagconfig --debug` を確認し、`--cable`・`--device`・`--instance` を明示指定する。 |
| `driver`（`-3`, `-4`） / `connection`（`-5`） | ケーブル抜線、ボード電源オフ、USB 切断。 | 電源・ケーブル接続を確認し、`--list-cables` で再確認後に `:c`。 |
| `contention`（エラー `-6`） | 他ツール（`nios2-terminal`、Quartus Programmer、別の `juart` 等）が UART を占有中（取得可能時は所有者名を表示）。 | 競合ツールを終了または切断してから `:c`。 |
| `library`（エラー `-9`） | FPGA の UART IP と Quartus ライブラリバージョンの非互換。 | FPGA デザインと互換のある Quartus インストールを指定する。 |
| `release` — ワーカー解放未確認 | Quartus 子プロセスの終了・回収がタイムアウトした。 | 外部プログラマを起動する前に、状態が `DISCONNECTED` になるまで `:d` を再試行する。 |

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

### 7.2 オプトイン実機 FPGA エコー受け入れテスト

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

Cyclone V **`5CEBA4F23C7`** + **USB-Blaster** + **Quartus Programmer 25.1** にて以下を確認済みです。

- [x] `direct` モードの即時エコーおよび明示的 `Enter`（`0x0D`）エコー
- [x] `0` / `3` / `63` / `64` / `65` / `256` / `4096` バイトの厳密な `buffer` 送信（空バッファ時は無送信、末尾制御バイトなし）
- [x] 生バイナリ `:hex` エコー（`00 01 08 09 0a 0d 1b 3a 7f 80 fe ff`）と JSONL の `tx`/`rx` 一致
- [x] `:d` によるリソース解放、外部トランスポートでの独立取得、未送信入力を保持した `:connect` 再接続
- [x] 外部プログラマによる揮発性 SRAM 再書き込みをまたいだ未送信入力の保持（自動再送なし）
- [x] Mintty 上のネイティブ Windows Python からの実機エコー通信

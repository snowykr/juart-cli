[English](README.md) | [日本語](README.ja.md) | [한국어](README.ko.md)

# juart-cli

Intel/Altera Quartus FPGA 환경을 위한 대화형 JTAG UART 터미널입니다. 즉시 전송(`direct`)과 줄 편집 후 전송(`buffer`), 정확한 바이너리 HEX 전송, 안전한 셸 전환, 선택적 JSONL 세션 로깅을 제공합니다.

## 주요 기능

- **이중 전송 모드**
  - `[direct]`(기본값): 출력 가능한 ASCII 키를 누르는 즉시 전송합니다(`Enter`는 `0x0D`, `Tab`은 `0x09`, `Backspace`는 `0x08`, `Ctrl+D`는 `0x04`). 로컬 TX 에코는 꺼져 있습니다.
  - `[buffer]`: 최대 4096바이트의 ASCII/Tab 입력을 로컬에서 편집한 뒤 전송합니다. `Enter`는 편집된 바이트**만** 전송하며 암묵적 CR/LF를 붙이지 않습니다. 빈 버퍼에서 유휴 상태의 `Enter`는 아무것도 전송하지 않습니다.
- **정확한 바이너리 전송 및 안전한 수신 렌더링**
  - `:hex <pairs>`로 줄 끝 문자 없이 임의의 바이너리 페이로드(1~4096바이트)를 그대로 전송할 수 있습니다.
  - `:view text`(제어 문자를 `\xNN`으로 이스케이프해 터미널 이스케이프 시퀀스 주입 방지)와 `:view hex` 수신 표시 모드를 전환할 수 있습니다.
- **서브프로세스로 격리된 Quartus 백엔드**
  - 벤더 네이티브 라이브러리(`jtag_client` / `jtag_atlantic`)는 UI 프로세스에 로드되지 않습니다.
  - 모든 벤더 I/O는 제한된 타임아웃이 적용된 별도 워커 프로세스에서 실행되며, 멈춤 발생 시 워커를 안전하게 종료·회수하고 수락된 바이트 수를 flush 완료와 분리해 기록합니다.
- **안전한 외부 명령 및 셸 전환**
  - `:d`(`:disconnect`)로 JTAG UART 점유를 해제하면서도 CLI와 미전송 버퍼를 그대로 유지할 수 있습니다.
  - 연결 해제(`DISCONNECTED`) 상태에서만 `:! [command]`로 외부 명령(예: FPGA 프로그래머)이나 대화형 셸을 실행하고, 복귀 후 `:c`(`:connect`)로 작업을 이어갈 수 있습니다.
- **선택적 구조화 JSONL 로깅**
  - `:log start <path>` / `:log stop`으로 수락된 TX 바이트, 원시 RX 바이트, 상태 전이, 전송 결과를 새 JSONL 파일에 기록합니다.
  - 디스크 I/O가 유한 큐를 가진 별도 워커 서브프로세스로 격리되어 있어 파일 오류나 큐 오버플로가 발생해도 UART 세션은 중단되지 않습니다.
- **부분 전송 및 재시도 처리**
  - 0바이트 수락이 확정된 실패에서는 명시적 재시도를 위해 텍스트 버퍼를 유지합니다.
  - 부분 수락 또는 전송 불확실 오류에서는 중복 명령 전송을 막기 위해 자동 재전송하지 않고 편집기를 비운 뒤 수락 바이트 수와 복구용 스냅샷을 표시합니다.

## 요구 사항

- **Python**: 3.12 이상 (64-bit)
- **패키지 관리자**: [`uv`](https://docs.astral.sh/uv/) (권장) 또는 기본 `pip` + `venv`
- **벤더 스택**: Python 런타임 아키텍처와 일치하는 Intel/Altera Quartus(또는 Quartus Programmer)
  - 네이티브 Windows x64 Python + Quartus `bin64` (`jtag_client.dll`, `jtag_atlantic.dll`, `jtagconfig.exe`)
  - Linux x64 Python + Quartus `linux64` (`libjtag_client.so`, `libjtag_atlantic.so`, `jtagconfig`)
- **하드웨어**: 케이블용 OS 드라이버, 실행 중인 JTAG 서버, JTAG UART 디자인이 이미 로드된 FPGA
  - 네이티브 FPGA 접근은 일치하는 벤더 스택을 갖춘 Windows x64 및 Linux x64에서 지원합니다. 모든 플랫폼이나 하드웨어를 지원한다는 의미는 아닙니다.
  - 예제 Tcl 스크립트와 FPGA 디자인 소스는 포함하지만 Quartus 도구, 벤더 라이브러리/IP 구현, 케이블 드라이버는 별도로 설치하고 FPGA도 별도로 프로그래밍해야 합니다. 사전 빌드한 `.sof` 비트스트림을 제공하는 경우 wheel이 아닌 별도 릴리즈 자산으로 배포합니다. 사용자가 실행하는 외부 명령·Tcl 스크립트는 사용자 권한으로 동작하며 샌드박스로 제한되지 않습니다.

## 빠른 시작

### PyPI에서 설치

```bash
uv tool install juart-cli
juart --help
```

또는 활성화된 가상 환경에서 `python -m pip install juart-cli`를 실행합니다. 두 방법 모두 소스 저장소를 내려받을 필요가 없습니다. 이 방식으로 설치했다면 아래 예제의 `uv run juart` 대신 `juart`를 사용합니다.

### 소스 저장소에서 `uv`로 설치

```bash
uv sync --dev
uv run juart --help
```

### 소스 저장소에서 `pip`로 설치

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

> `pip` 환경에서는 `uv run juart` 대신 `.venv\Scripts\juart.exe`(또는 가상 환경 활성화 후 `juart` / `python -m juart`)로 실행하세요.

### 하드웨어 연결

Quartus 설치 경로를 지정하고 연결 전에 드라이버와 케이블을 확인합니다.

```powershell
# PowerShell (Windows) — 실제 Quartus 설치 경로로 변경하세요
$env:QUARTUS_ROOTDIR = 'C:\altera_lite\25.1std\quartus'
uv run juart --list-drivers
uv run juart --list-cables

# 대화형 터미널 실행 (대상이 유일하면 자동 연결)
juart
```

```bash
# Cygwin (Bash / Mintty) — 네이티브 Windows Python 가상 환경으로 실행하고 :! 셸을 Cygwin Bash로 지정
export QUARTUS_ROOTDIR='C:\altera_lite\25.1std\quartus'
/cygdrive/c/path/to/juart-cli/.venv/Scripts/python.exe -m juart --shell "$(cygpath -w /bin/bash)"
```

```bash
# Linux (bash) — 실제 Quartus 설치 경로로 변경하세요
export QUARTUS_ROOTDIR=/opt/intelFPGA/quartus
uv run juart --list-drivers
uv run juart --list-cables

# 케이블, 디바이스, UART 인스턴스를 명시해 실행
uv run juart --cable "USB-Blaster [USB-0]" --device 1 --instance 0
```

CLI는 `juart` 또는 `python -m juart`로 실행할 수 있습니다. CMD, Git Bash, Cygwin `PATH`, WSL 세부 절차는 [운영 런북 및 사용자 가이드](docs/user-guide.ko.md)를 참고하세요.

## 내장 예제

이 기능은 현재 체크아웃과 여기서 빌드한 wheel에 포함되며, 기존 PyPI 0.2.0에는 없습니다. 소스 체크아웃에서는 아래 `juart` 대신 `uv run juart`를 사용하세요.

wheel과 sdist에는 `juart` 패키지 내부의 `examples/scripts/memset.tcl`, `examples/scripts/memget.tcl` 및 `examples/fpga`의 FPGA 소스가 포함됩니다. FPGA 예제의 대상은 **Cyclone V 5CEBA4F23C7을 탑재한 DE0-CV**입니다. `echo`는 JTAG UART 바이트 에코를, `echo_memory`는 여기에 메모리 읽기/쓰기 명령용 편집 가능한 메모리 인스턴스를 추가합니다. 다른 보드는 해당 디바이스와 핀 할당에 맞게 수정해야 하며 범용 하드웨어 디자인은 아닙니다.

내장 예제를 **새** 디렉터리로 복사한 뒤(기존 대상은 거부), 별도로 설치한 Quartus 도구가 `PATH`에 있는 환경에서 빌드합니다.

```bash
juart --copy-examples ./juart-examples
cd juart-examples/fpga
quartus_sh -t build.tcl echo
# 또는 UART 에코 + 메모리 예제 빌드:
quartus_sh -t build.tcl echo_memory
```

`juart`로 연결하기 전에 Quartus Programmer로 생성된 `.sof`를 해당 보드에 프로그래밍하세요. Python 패키지에는 사전 빌드한 비트스트림을 포함하지 않습니다. 예제의 저작권·라이선스 고지를 유지하세요. 벤더 IP 구현에는 프로젝트의 MIT 라이선스가 아닌 해당 벤더 라이선스가 적용됩니다.

## CLI 옵션

| 옵션 | 설명 |
| --- | --- |
| `--version` | 버전을 출력하고 종료합니다. |
| `--driver {quartus}` | 전송 드라이버 백엔드(기본값: `quartus`). |
| `--list-drivers` | `--quartus-root` / `QUARTUS_ROOTDIR`에 Quartus x64 파일이 있는지 확인합니다. |
| `--list-cables` | `jtagconfig --listhardware`로 로컬 JTAG 케이블 목록을 조회합니다. |
| `--cable CABLE` | `--list-cables`가 출력한 정확한 케이블 식별자. |
| `--device N` | JTAG 체인의 1부터 시작하는 디바이스 인덱스. |
| `--instance N` | JTAG UART 인스턴스 인덱스(`0`–`255`). |
| `--quartus-root PATH` | Quartus 설치 디렉터리(`QUARTUS_ROOTDIR`보다 우선). |
| `--shell PATH` | `:!`에 사용할 셸 실행 파일(`cmd`, `powershell`, `pwsh`, `sh`, `bash`, `zsh`, `dash`, `ksh`, `fish`). |
| `--hdl-dir PATH` | `memset.tcl` / `memget.tcl`이 있는 선택적 사용자 스크립트 디렉터리. 기본값은 내장 예제 스크립트입니다(Windows Python에서는 네이티브 Windows 경로 사용). |
| `--copy-examples DIRECTORY` | 내장 스크립트와 FPGA 소스를 새 디렉터리로 복사하고 종료합니다. 기존 대상은 덮어쓰지 않습니다. |

> `--list-drivers`, `--list-cables`, `--copy-examples`는 상호 배타적이며 비대화형으로 실행됩니다. 대화형 세션을 시작하려면 TTY가 필요합니다.

## 대화형 명령 및 단축키

두 전송 모드 어디에서나 `:`를 누르면 명령 입력 모드로 진입합니다(리터럴 콜론은 `::`로 전송/삽입).

| 명령 / 키 | 동작 |
| --- | --- |
| `:direct`, `:buffer` | 전송 모드 전환(`direct`로 돌아가기 전에 대기 중인 버퍼를 전송하거나 비워야 합니다). |
| `:c` / `:connect` | 지정한 JTAG UART 대상에 연결합니다. |
| `:d` / `:disconnect` | CLI와 대기 중인 버퍼를 유지한 채 JTAG UART 점유를 해제합니다. |
| `:r` / `:reconnect` | 연결을 해제한 뒤 다시 연결합니다. |
| `:s` / `:status` | 연결 상태, 모드, 대기 바이트 수, 표시 형식, 로그, 셸, 마지막 오류를 표시합니다. |
| `:i` / `:info` | 드라이버, 확정된 대상(`cable`, `device`, `instance`), 상태, 워커 메타데이터를 표시합니다. |
| `:h` / `:help` | 터미널 내 도움말을 표시합니다. |
| `:q` / `:quit`, `Ctrl+C` | 리소스를 해제하고 활성 로그를 플러시·종료한 뒤 나갑니다. 메모리 작업 중 `Ctrl+C`는 종료 대신 해당 작업만 취소합니다. |
| `:hex <pairs>` | 공백으로 구분된 2자리 HEX 바이트(1~4096바이트) 전송(빈 버퍼 및 유휴 연결 필요). |
| `:view text\|hex` | 수신 표시를 이스케이프된 텍스트와 대문자 HEX 간에 전환합니다. |
| `:log start <path>` | 새 JSONL 로그 파일을 배타적으로 생성해 기록 시작(공백이 포함된 경로는 따옴표로 감쌈). |
| `:log stop` | 활성 JSONL 로그 파일을 플러시하고 닫습니다. |
| `:memeset <instance> <filename>` / `:mset <instance> <filename>` | `.mif` 또는 `.hex` 파일로 메모리 인스턴스를 씁니다. |
| `:memget <instance> <filename>` / `:mget <instance> <filename>` | 메모리 인스턴스를 새 `.mif` 또는 `.hex` 파일로 읽습니다. 기존 대상 파일은 거부합니다. |
| `:! [command]` | 셸 명령을 실행하거나 대화형 셸을 엽니다(`:d`로 `DISCONNECTED` 상태가 먼저 필요). |
| `::` | 리터럴 `:`를 전송(`direct`)하거나 버퍼에 삽입(`buffer`)합니다. |
| `Esc` | 명령 입력 취소 또는 `buffer` 모드에서 대기 중인 버퍼 비우기. |
| `Tab`, `Up` / `Down` | 명령 자동 완성 및 세션 로컬 명령 이력 탐색(명령 입력 모드). |

## 메모리 읽기/쓰기

**업그레이드 전에 이전 버전의 모든 `juart` 세션을 종료하고 워커 종료를 확인하세요.** 이전 버전과 다른 JTAG 프로그램은 공통 잠금에 참여하지 않으며 자동으로 탐지·종료되지 않습니다. 메모리 작업과 동시에 실행하지 마세요.

`:memeset` / `:mset`은 UART 연결 해제 전에 입력 파일의 비공개 복사본을 만듭니다. 이후 원본을 수정하거나 교체해도 해당 작업의 입력은 바뀌지 않습니다. 도구 해제가 확인된 뒤 복사본을 삭제하지만, 프로세스를 강제 종료하면 비공개 임시 파일이 남을 수 있습니다. 덤프 명령은 먼저 비공개 임시 공간에 기록한 뒤 기존 파일을 덮어쓰지 않고 새 출력 파일로 복사·게시합니다. 대상 파일시스템은 하드 링크를 지원해야 합니다(예: NTFS, ext4). 지원하지 않으면 기존 대상을 덮어쓰지 않고 실패합니다.

Linux 메모리 작업은 **커널 5.3 이상**과 정상 동작하는 `pidfd_open` / `pidfd_send_signal`이 필요하며, 도구 실행 전에 지원 여부를 검사합니다. 같은 OS 계정·상태 디렉터리에서는 한 `juart` 프로세스만 하드웨어를 소유할 수 있습니다. UART 연결은 워커 종료·회수가 확인될 때까지 공통 잠금을 유지하므로, 다른 프로세스에서 메모리에 접근하려면 먼저 연결을 해제하세요.

메모리 명령에는 별도로 설치한 Quartus `quartus_stp`와 호환되는 메모리 지원 FPGA 디자인이 필요합니다. 기본값으로 내장 `memset.tcl` / `memget.tcl` 예제 스크립트를 사용하므로 스크립트 디렉터리를 설정하지 않고 `juart`로 시작합니다. 검토한 사용자 스크립트로 대체할 때만 `--hdl-dir`을 지정하며, Windows Python에는 네이티브 Windows 경로를 전달합니다.

```powershell
juart --hdl-dir "C:/my-scripts"
```

Cygwin에서 Windows Python을 실행하며 사용자 스크립트를 지정할 때는 디렉터리를 변환합니다(아래 구문은 POSIX 셸 전용).

```bash
juart --hdl-dir "$(cygpath -w /path/to/my-scripts)"
```

와일드카드 없이 유일하게 식별되는 메모리 인스턴스의 정확한 이름과 소문자 `.mif` 또는 `.hex` 확장자를 사용합니다. 상대 메모리 파일 경로는 현재 작업 디렉터리를 기준으로 해석하며 공백이 있는 경로는 따옴표로 감쌉니다. Windows 프로세스에 절대 경로를 전달할 때는 `/cygdrive/...`가 아닌 네이티브 Windows 경로(예: `"C:/work/memory files/input.mif"`)를 사용합니다.

```text
:memeset ram_inst "memory files/input.mif"
:memget ram_inst "memory files/readback.hex"
```

`:mset`과 `:mget`은 별칭입니다. `:memget` / `:mget`에는 새 출력 파일을 지정하세요. 기존 파일은 덮어쓰지 않습니다. 안전 검사는 선택한 UART 대상과 일치하는 단일 케이블·단일 FPGA 및 유일하게 일치하는 정확한 메모리 이름만 허용합니다. `juart` 자체는 FPGA 프로그래밍이나 플래시 쓰기를 요청하지 않습니다. 다만 **Tcl 스크립트는 샌드박스가 아닌 신뢰해야 할 코드**이며, 사용자 권한으로 하드웨어 프로그래밍·플래시 쓰기나 다른 도구 실행을 할 수 있습니다. 사용자 지정 대체 스크립트를 포함해 검토한 메모리 전용 스크립트만 사용하세요. 대상 검사는 스크립트의 임의 동작까지 제한하지 않습니다.

도구 실행 전에 UART 연결을 자동으로 해제합니다. 도구 실행이 실패해도 프로세스가 안전하게 종료·회수된 후에는 이전에 연결되어 있던 UART만 재연결하며, 그렇지 않으면 연결 해제 상태를 유지합니다. 미전송 버퍼는 보존하며 자동 재전송하지 않습니다. 도구 출력은 터미널에 실시간으로 표시되고 stdout/stderr 합산 한도는 1 MiB, 타임아웃은 120초입니다. 도구 실패와 재연결 실패도 표시합니다. 기존 `:!` 셸 전환은 계속 사용할 수 있으며 여전히 `:d`로 먼저 연결을 해제해야 합니다.

## 개발 및 테스트

```bash
# 하드웨어 비의존 단위·통합 테스트 실행
uv run pytest

# Ruff 린트 검사
uv run ruff check .

# wheel 및 sdist 패키지 빌드
uv build
```

[`tests/test_hardware.py`](tests/test_hardware.py)의 실장비 수락 테스트는 기본적으로 건너뛰며, 바이트 에코(루프백) 동작을 하는 임의의 JTAG UART 디자인이 로드된 보드에 대해 `JUART_RUN_HARDWARE=1`을 명시적으로 설정해야 실행됩니다. 지원되는 Windows/Linux 벤더 스택에서 `juart-cli`는 표준 Intel/Altera JTAG UART IP를 제공하는 호환 FPGA 디자인과 통신할 수 있습니다. 내장 예제는 위 DE0-CV 디바이스를 대상으로 합니다.

## 릴리즈 (관리자)

CI는 잠금 파일 고정 설치, Ruff, Windows/Linux/macOS 테스트, 빌드한 패키지의 pip/uv 설치 검증을 수행합니다. 호스팅 CI에서는 실장비 FPGA 테스트를 실행하지 않습니다.

최초 설정:

1. 워크플로를 `main`에 push하고 저장소 Settings → Environments에서 **`pypi`** 환경을 만듭니다. 지원되는 경우 승인 보호도 설정합니다.
2. [PyPI Publishing](https://pypi.org/manage/account/publishing/)에서 **pending publisher**를 등록합니다: 프로젝트 `juart-cli`, 소유자 `snowykr`, 저장소 `juart-cli`, 워크플로 파일명 **`publish.yml`**, 환경 **`pypi`**. 이미 PyPI 프로젝트가 있다면 해당 프로젝트의 trusted publisher를 설정합니다. API 토큰 secret은 필요 없습니다.

릴리즈 절차:

1. `pyproject.toml`과 `src/juart/__init__.py`의 버전을 동일하게 변경하고 `uv lock`을 실행한 뒤 `main`에 커밋·push합니다. `X.Y.Z` 또는 `X.Y.Zrc1` 같은 사전 릴리즈 버전을 사용합니다.
2. **Actions → Prepare release → Run workflow**를 `main`에서 실행합니다. 검증을 통과하면 해당 커밋을 대상으로 자동 생성 릴리즈 노트가 포함된 `v<버전>` 초안을 만듭니다. 기존 태그는 재사용하지 않습니다.
3. 초안을 검토하고 직접 **Publish release**를 누릅니다. **Publish release** 워크플로가 태그·버전·main 이력을 확인하고 CI를 다시 실행한 뒤, 검증된 wheel/sdist를 OIDC로 PyPI에 게시합니다. 같은 파일과 `SHA256SUMS`를 GitHub 릴리즈에도 첨부합니다.

초안 생성만으로 PyPI에 게시되지는 않습니다. `GITHUB_TOKEN`을 사용하는 다른 워크플로가 릴리즈까지 게시하면 후속 게시 워크플로가 트리거되지 않으므로, 최종 게시는 직접 수행합니다. 저장소가 비공개여도 PyPI 패키지는 공개되며 게시한 버전은 덮어쓸 수 없습니다. 일부 파일만 업로드된 실패는 PyPI 상태를 확인한 뒤 처리해야 하며, 기존 파일을 자동으로 건너뛰지 않습니다. GitHub 첨부만 실패했다면 성공한 PyPI 작업이 아니라 실패한 첨부 작업만 재실행합니다.

첫 게시가 성공하면 사용자는 `pip install juart-cli` 또는 `uv tool install juart-cli`로 설치하고 `juart`를 실행할 수 있습니다. Quartus와 케이블 드라이버는 별도 설치가 필요합니다.

## 문서

- **사용자 가이드 / 운영 런북**
  - [English (`docs/user-guide.en.md`)](docs/user-guide.en.md)
  - [日本語 (`docs/user-guide.ja.md`)](docs/user-guide.ja.md)
  - [한국어 (`docs/user-guide.ko.md`)](docs/user-guide.ko.md)

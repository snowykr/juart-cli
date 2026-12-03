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
- **정직한 전송 결과 회계**
  - 0바이트 수락이 확정된 실패에서는 명시적 재시도를 위해 텍스트 버퍼를 유지합니다.
  - 부분 수락 또는 전송 불확실 오류에서는 중복 명령 전송을 막기 위해 자동 재전송하지 않고 편집기를 비운 뒤 수락 바이트 수와 복구용 스냅샷을 표시합니다.

## 요구 사항

- **Python**: 3.12 이상 (64-bit)
- **패키지 관리자**: [`uv`](https://docs.astral.sh/uv/) (권장) 또는 기본 `pip` + `venv`
- **벤더 스택**: Python 런타임 아키텍처와 일치하는 Intel/Altera Quartus(또는 Quartus Programmer)
  - 네이티브 Windows x64 Python + Quartus `bin64` (`jtag_client.dll`, `jtag_atlantic.dll`, `jtagconfig.exe`)
  - Linux x64 Python + Quartus `linux64` (`libjtag_client.so`, `libjtag_atlantic.so`, `jtagconfig`)
- **하드웨어**: 케이블용 OS 드라이버, 실행 중인 JTAG 서버, JTAG UART 디자인이 이미 로드된 FPGA
  - `juart-cli`는 벤더 라이브러리, OS 드라이버, 비트스트림을 배포하지 않으며 FPGA를 자동으로 프로그래밍하거나 플래시하지 않습니다.

## 빠른 시작

### `uv`로 설치 (권장)

```bash
uv sync --dev
uv run juart --help
```

### `pip`로 설치 (`uv` 없이 사용)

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
uv run juart --quartus-root $env:QUARTUS_ROOTDIR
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

> `--list-drivers`와 `--list-cables`는 상호 배타적이며 비대화형으로 실행됩니다. 대화형 세션을 시작하려면 TTY가 필요합니다.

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
| `:q` / `:quit`, `Ctrl+C` | 리소스를 해제하고 활성 로그를 플러시·종료한 뒤 나갑니다. |
| `:hex <pairs>` | 공백으로 구분된 2자리 HEX 바이트(1~4096바이트) 전송(빈 버퍼 및 유휴 연결 필요). |
| `:view text\|hex` | 수신 표시를 이스케이프된 텍스트와 대문자 HEX 간에 전환합니다. |
| `:log start <path>` | 새 JSONL 로그 파일을 배타적으로 생성해 기록 시작(공백이 포함된 경로는 따옴표로 감쌈). |
| `:log stop` | 활성 JSONL 로그 파일을 플러시하고 닫습니다. |
| `:! [command]` | 셸 명령을 실행하거나 대화형 셸을 엽니다(`:d`로 `DISCONNECTED` 상태가 먼저 필요). |
| `::` | 리터럴 `:`를 전송(`direct`)하거나 버퍼에 삽입(`buffer`)합니다. |
| `Esc` | 명령 입력 취소 또는 `buffer` 모드에서 대기 중인 버퍼 비우기. |
| `Tab`, `Up` / `Down` | 명령 자동 완성 및 세션 로컬 명령 이력 탐색(명령 입력 모드). |

## 개발 및 테스트

```bash
# 하드웨어 비의존 단위·통합 테스트 실행
uv run pytest

# Ruff 린트 검사
uv run ruff check .

# wheel 및 sdist 패키지 빌드
uv build
```

[`tests/test_hardware.py`](tests/test_hardware.py)의 실장비 수락 테스트는 기본적으로 건너뛰며, 바이트 에코(루프백) 동작을 하는 임의의 JTAG UART 디자인이 로드된 보드에 대해 `JUART_RUN_HARDWARE=1`을 명시적으로 설정해야 실행됩니다. `juart-cli` 본체는 표준 Intel/Altera JTAG UART IP를 포함한 어떤 FPGA 디자인에서도 동작합니다.

## 문서

- **사용자 가이드 / 운영 런북**
  - [English (`docs/user-guide.en.md`)](docs/user-guide.en.md)
  - [日本語 (`docs/user-guide.ja.md`)](docs/user-guide.ja.md)
  - [한국어 (`docs/user-guide.ko.md`)](docs/user-guide.ko.md)

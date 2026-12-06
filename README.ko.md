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
- **서브프로세스로 격리된 Quartus 및 macOS 백엔드**
  - Windows/Linux의 Quartus 라이브러리(`jtag_client` / `jtag_atlantic`)와 macOS의 `libftdi1` / `libusb`는 UI가 아닌 전용 자식 워커에서만 로드합니다.
  - 모든 네이티브 I/O에는 유한한 타임아웃이 적용됩니다. Quartus는 수락된 바이트 수와 flush 완료를 분리하며, 직접 USB에 접근하는 자체 `macos` 드라이버는 하드웨어가 확인한 수락 접두부만 보고하고 RX/TX를 독립적으로 처리합니다.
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
- **Windows/Linux 벤더 스택**: Python 런타임 아키텍처와 일치하는 Intel/Altera Quartus(또는 Quartus Programmer)
  - 네이티브 Windows x64 Python + Quartus `bin64` (`jtag_client.dll`, `jtag_atlantic.dll`, `jtagconfig.exe`)
  - Linux x64 Python + Quartus `linux64` (`libjtag_client.so`, `libjtag_atlantic.so`, `jtagconfig`)
- **macOS**: Python과 아키텍처가 일치하는 Homebrew 라이브러리(`brew install libftdi libusb`). arm64는 `/opt/homebrew/opt/libftdi/lib/libftdi1.dylib`와 `/opt/homebrew/opt/libusb/lib/libusb-1.0.dylib`, x86_64는 `/usr/local/opt/libftdi/lib/libftdi1.dylib`와 `/usr/local/opt/libusb/lib/libusb-1.0.dylib`를 사용합니다. 다른 위치의 라이브러리를 쓰려면 환경 변수 `JUART_LIBFTDI`와 `JUART_LIBUSB`에 각 dylib의 절대 경로를 지정하세요. Python 포크 패키지나 별도 Python 바인딩은 필요 없으며, 표준 `ctypes`를 자식 워커에서만 사용합니다. wheel/sdist에는 자체 Python 모듈을 포함하되 네이티브 dylib는 번들하지 않습니다. macOS UART 연결과 메모리 작업에는 Quartus 설치가 필요하지 않습니다.
- **하드웨어**: JTAG UART 디자인이 이미 로드된 FPGA. Windows/Linux는 케이블 OS 드라이버와 실행 중인 JTAG 서버가 필요합니다. macOS는 JTAG 서버 없이 직접 USB에 접근하므로 OS 권한과 USB를 점유한 드라이버·다른 도구를 확인하세요.
  - macOS 실장비 확인 범위는 **DE0-CV(5CEBA4F23C7)·USB-Blaster I(serial `91d28408`)·macOS arm64** 구성입니다. 임의의 하드웨어·토폴로지 지원을 뜻하지 않으며 중첩 계층은 지원하지 않습니다. 확인 내용과 한계는 [사용자 가이드 §7.4](docs/user-guide.ko.md#74-macos-통합-백엔드의-실장비-확인-범위)를 참고하세요.
  - 예제 Tcl 스크립트와 FPGA 디자인 소스는 포함하지만 Quartus 도구, 벤더 라이브러리/IP 구현, 케이블 드라이버는 별도로 설치하고 FPGA도 별도로 프로그래밍해야 합니다. 사전 빌드한 `.sof` 비트스트림을 제공하는 경우 wheel이 아닌 별도 릴리즈 자산으로 배포합니다. 사용자가 실행하는 외부 명령·Tcl 스크립트는 사용자 권한으로 동작하며 샌드박스로 제한되지 않습니다.

## 빠른 시작

macOS 통합은 현재 소스와 여기서 새로 빌드한 패키지의 기능입니다. 기존 PyPI 릴리즈에 포함되었다는 뜻이 아니며 이 변경은 새 릴리즈를 게시하지 않습니다.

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
# Linux / macOS (bash)
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/juart --help
```

> `pip` 환경에서는 `uv run juart` 대신 `.venv\Scripts\juart.exe`(또는 가상 환경 활성화 후 `juart` / `python -m juart`)로 실행하세요.

### 하드웨어 연결

Windows/Linux에서는 Quartus 설치 경로를 지정하고 연결 전에 드라이버와 케이블을 확인합니다. macOS 절차는 아래 별도 예제를 사용하세요.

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

```bash
# macOS — Python과 같은 아키텍처의 Homebrew 사용
brew install libftdi libusb
uv run juart --list-drivers
uv run juart --list-cables
uv run juart --driver macos
```

기본 `--driver auto`는 Darwin에서 `macos`, 지원하는 Windows/Linux에서 `quartus`를 선택합니다. 호환되지 않는 드라이버를 명시하면 오류로 종료하며 다른 드라이버로 대체하지 않습니다. `--list-drivers`는 탭으로 구분한 `quartus`와 `macos` 두 행을 출력하며, 파일·플랫폼 메타데이터만 확인하고 라이브러리를 로드하거나 USB를 스캔하지 않습니다. `auto`는 선택 규칙이지 별도 드라이버 행이 아닙니다. macOS에서 명시한 `--quartus-root`는 하드웨어 접근 전에 거부하며, 환경의 `QUARTUS_ROOTDIR`는 무시합니다. 메모리 명령(`:mset`/`:memeset`, `:mget`/`:memget`)은 macOS에서도 Quartus 없이 네이티브로 동작합니다([메모리 읽기/쓰기](#메모리-읽기쓰기) 참고).

macOS `--cable`에는 현재 `--list-cables`가 출력한 정확한 `usbblaster:<pid4hex>:<bus>:<address>:<serialUTF8hex-or-dash>` 식별자를 사용합니다. PID는 4자리 16진수, bus/address는 10진수, serial은 UTF-8 바이트의 16진수(없으면 `-`)입니다. 재연결하면 bus/address가 달라질 수 있으며, 오래된 식별자로 다른 케이블에 자동 연결하지 않습니다. `--device`는 양수이며 TDO에 가장 가까운 디바이스가 `1`입니다. `--instance`는 실제 탐색된 런타임 ID `0`–`255`로, HDL 요청 ID·허브 주소·목록 인덱스가 아닙니다. 생략한 선택자는 지원 대상이 유일할 때만 결정하며, 불완전한 스캔·모호성·중복 런타임 ID는 거부합니다. 중첩 계층은 지원하지 않습니다.

한 번에 하나의 대상만 선택합니다. 같은 OS 계정·상태 디렉터리의 전역 잠금과 원본 엔진 호환 케이블 잠금을 함께 사용하며, 워커 종료·회수가 확인될 때까지 점유를 유지합니다. 다른 UART를 선택하거나 `:!`로 셸을 열기 전에 `:d`로 해제를 완료하세요. 케이블 잠금은 고정 VID와 PID/bus/address를 기준으로 하며 serial은 선택 메타데이터일 뿐입니다.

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
| `--driver {auto,quartus,macos}` | 기본값 `auto`: Darwin은 `macos`, 지원하는 Windows/Linux는 `quartus`. 호환되지 않는 명시적 선택은 거부합니다. |
| `--list-drivers` | `quartus` / `macos` 두 행의 플랫폼·필수 파일 메타데이터 확인(네이티브 로드·USB 스캔 없음). |
| `--list-cables` | 선택한 드라이버로 로컬 케이블 열거(Quartus: `jtagconfig --listhardware`, macOS: 격리 워커의 직접 USB 탐색). |
| `--cable CABLE` | `--list-cables`가 출력한 정확한 케이블 식별자. |
| `--device N` | 양수 JTAG 디바이스 번호(macOS에서는 TDO에 가장 가까운 디바이스가 `1`). |
| `--instance N` | JTAG UART 런타임 ID(`0`–`255`); macOS에서는 HDL ID·허브 주소·목록 인덱스가 아닙니다. |
| `--quartus-root PATH` | Quartus 설치 디렉터리(`QUARTUS_ROOTDIR`보다 우선). macOS에서는 명시적 지정 거부, 환경 변수 무시. |
| `--shell PATH` | `:!`에 사용할 셸 실행 파일(`cmd`, `powershell`, `pwsh`, `sh`, `bash`, `zsh`, `dash`, `ksh`, `fish`, `csh`, `tcsh`. macOS와 Linux에서는 그 밖의 셸도 사용할 수 있습니다). |
| `--hdl-dir PATH` | `memset.tcl` / `memget.tcl`이 있는 사용자 스크립트 디렉터리. 기본값은 내장 스크립트입니다. |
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
| `:memset <instance> <filename>` / `:mset <instance> <filename>` | `.mif` 또는 `.hex` 파일로 메모리 인스턴스를 씁니다(`:memeset`도 사용할 수 있습니다). |
| `:memget <instance> <filename>` / `:mget <instance> <filename>` | 메모리 인스턴스를 새 `.mif` 또는 `.hex` 파일로 읽습니다. 기존 대상 파일은 거부합니다. |
| `:! [command]` | 셸 명령을 실행하거나 대화형 셸을 엽니다(`:d`로 `DISCONNECTED` 상태가 먼저 필요). |
| `::` | 리터럴 `:`를 전송(`direct`)하거나 버퍼에 삽입(`buffer`)합니다. |
| `Esc` | 명령 입력 취소 또는 `buffer` 모드에서 대기 중인 버퍼 비우기. |
| `Tab`, `Up` / `Down` | 명령 자동 완성 및 세션 로컬 명령 이력 탐색(명령 입력 모드). |

## 메모리 읽기/쓰기

Windows/Linux에서는 Quartus `quartus_stp`로 메모리 명령을 실행합니다. macOS에서는 `--driver macos`(macOS 기본값)가 Quartus 없이 네이티브로 실행하며, 내장 스크립트·안전 검사·UART 처리 방식은 Windows/Linux와 같습니다. macOS 메모리 도구는 격리된 자식 프로세스에서 실행되고, UART와 같은 juart 공통 하드웨어 잠금을 보유합니다.

macOS에서는 `juart`를 실행하는 Python에 tkinter를 통한 Tcl이 포함되어 있어야 합니다. uv가 관리하는 Python(예: 소스 체크아웃에서 `uv run juart`)에는 포함되어 있습니다. Homebrew Python을 쓴다면 대응하는 `python-tk` formula를 설치하는 방법도 있습니다. `python -c "import tkinter; tkinter.Tcl()"`로 확인할 수 있습니다. Tcl이 없으면 메모리 명령은 사전 검사에서 `this Python has no Tcl (tkinter) for memory scripts; run juart with a Python that includes tkinter, such as a uv-managed Python`를 출력하고 실패하며, UART 연결은 그대로 유지됩니다.

macOS 메모리 접근은 USB-Blaster로 연결한 DE0-CV Cyclone V 5CEBA4F23C7(IDCODE `0x02B050DD`)에서 실장비로 확인했습니다. 확인 범위는 2·7·8·32·40비트 폭의 RAM 인스턴스, `.mif`와 `.hex`, Quartus 25.1std 덤프와 대조한 전체·부분·오프셋 읽기/쓰기, 사용자 `--hdl-dir` 스크립트, 타임아웃·취소 후 복구입니다. 이 보드에서 측정한 속도는 32비트 워드 기준 읽기 약 5,000워드/초, 쓰기 약 8,500워드/초입니다. 버전 0 SLD 메모리 노드가 포함된 디자인은 받지 않으므로 최신 Quartus로 다시 빌드하세요. 파일 해석은 정해진 크기 제한 안에서 Quartus의 MIF / Intel HEX 동작에 맞췄으며, 규칙과 제한은 [사용자 가이드](docs/user-guide.ko.md)에 정리되어 있습니다.

**업그레이드 전에 이전 버전의 모든 `juart` 세션을 종료하고 워커 종료를 확인하세요.** 이전 버전과 다른 JTAG 프로그램은 공통 잠금에 참여하지 않으며 자동으로 탐지·종료되지 않습니다. 메모리 작업과 동시에 실행하지 마세요.

`:memeset` / `:mset`은 UART 연결 해제 전에 입력 파일의 비공개 복사본을 만듭니다. 이후 원본을 수정하거나 교체해도 해당 작업의 입력은 바뀌지 않습니다. 도구 해제가 확인된 뒤 복사본을 삭제하지만, 프로세스를 강제 종료하면 비공개 임시 파일이 남을 수 있습니다. 덤프 명령은 먼저 비공개 임시 공간에 기록한 뒤 기존 파일을 덮어쓰지 않고 새 출력 파일로 복사·게시합니다. 대상 파일시스템은 하드 링크를 지원해야 합니다(예: NTFS, ext4). 지원하지 않으면 기존 대상을 덮어쓰지 않고 실패합니다.

Linux 메모리 작업은 **커널 5.3 이상**과 정상 동작하는 `pidfd_open` / `pidfd_send_signal`이 필요하며, 도구 실행 전에 지원 여부를 검사합니다. 같은 OS 계정·상태 디렉터리에서는 한 `juart` 프로세스만 하드웨어를 소유할 수 있습니다. UART 연결은 워커 종료·회수가 확인될 때까지 공통 잠금을 유지하므로, 다른 프로세스에서 메모리에 접근하려면 먼저 연결을 해제하세요.

메모리 명령에는 호환되는 메모리 지원 FPGA 디자인이 필요하며, Windows/Linux에서는 별도로 설치한 Quartus `quartus_stp`도 필요합니다. 기본값으로 내장 `memset.tcl` / `memget.tcl` 예제 스크립트를 사용하므로 스크립트 디렉터리를 설정하지 않고 `juart`로 시작합니다. 검토한 사용자 스크립트로 대체할 때만 `--hdl-dir`을 지정하며, Windows Python에는 네이티브 Windows 경로를 전달합니다.

```powershell
juart --hdl-dir "C:/my-scripts"
```

Cygwin에서 Windows Python을 실행하며 사용자 스크립트를 지정할 때는 디렉터리를 변환합니다(아래 구문은 POSIX 셸 전용).

```bash
juart --hdl-dir "$(cygpath -w /path/to/my-scripts)"
```

macOS에서는 POSIX 경로를 지정합니다.

```bash
juart --hdl-dir ~/my-scripts
```

macOS의 사용자 스크립트도 Quartus 인시스템 메모리 Tcl 명령 `get_hardware_names`, `get_device_names`, `get_editable_mem_instances`, `begin_memory_edit`, `end_memory_edit`, `read_content_from_memory`, `write_content_to_memory`, `save_content_from_memory_to_file`, `update_content_to_memory_from_file`(`-timeout` 옵션 포함)과 `qexit -success` / `qexit -error`(`quartus_stp`와 같이 종료 상태 0 / 3)를 똑같이 사용합니다. macOS에서 쓸 수 있는 것은 이 명령들과 메시지를 출력하는 `post_message`입니다. `package require ::quartus::insystem_memory_edit`는 성공하지만, 그 밖의 Quartus Tcl 패키지와 명령, `quartus(version)` 같은 변수는 없습니다. 스크립트는 Python 설치에 포함된 Tcl(8.6 또는 9.0)에서 실행되며, 케이블 이름은 `--list-cables`가 표시하는 형식입니다. macOS에서 `begin_memory_edit`는 해당 장치에서 가장 최근에 `get_editable_mem_instances`가 돌려준 목록과 다른 인스턴스를 거부합니다. 또 각 데이터 명령은 데이터 전송 직전에 해당 메모리 노드의 정보를 다시 읽고(확인한 보드에서 약 50 ms), 편집 중에 인스턴스가 바뀌었으면 실행하지 않습니다. 메모리 명령이 데이터를 전송하는 도중의 FPGA 재구성은 이 확인 범위 밖이므로, 메모리 명령 실행 중에는 FPGA를 재구성하지 마세요.

와일드카드 없이 유일하게 식별되는 메모리 인스턴스의 정확한 이름과 소문자 `.mif` 또는 `.hex` 확장자를 사용합니다. 상대 메모리 파일 경로는 현재 작업 디렉터리를 기준으로 해석하며 공백이 있는 경로는 따옴표로 감쌉니다. Windows 프로세스에 절대 경로를 전달할 때는 `/cygdrive/...`가 아닌 네이티브 Windows 경로(예: `"C:/work/memory files/input.mif"`)를 사용합니다.

```text
:memeset ram_inst "memory files/input.mif"
:memget ram_inst "memory files/readback.hex"
```

`:mset`과 `:mget`은 별칭입니다. `:memget` / `:mget`에는 새 출력 파일을 지정하세요. 기존 파일은 덮어쓰지 않습니다. 안전 검사는 세션에서 선택한 케이블을 사용합니다(선택한 케이블이 없으면 연결된 케이블이 정확히 하나여야 합니다). 그 케이블의 체인에 있는 단일 FPGA와 유일하게 일치하는 정확한 메모리 이름만 허용합니다. `juart` 자체는 FPGA 프로그래밍이나 플래시 쓰기를 요청하지 않습니다. 다만 **Tcl 스크립트는 샌드박스가 아닌 신뢰해야 할 코드**이며, 사용자 권한으로 하드웨어 프로그래밍·플래시 쓰기나 다른 도구 실행을 할 수 있습니다. 사용자 지정 대체 스크립트를 포함해 검토한 메모리 전용 스크립트만 사용하세요. 대상 검사는 스크립트의 임의 동작까지 제한하지 않습니다.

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

**macOS 실장비 확인**: 위 구성에서 설치된 자체 백엔드로 65,536바이트 정확 에코, 흐름 제어를 적용한 1 MiB 에코(실측 600.5초), 연결·해제 105회와 수신을 배출하지 않을 때의 타임아웃·취소·워커 강제 종료를 확인했습니다.

실제 분리는 프로브 사이에 발생했으며, 이 구성에서는 USB 케이블이 보드에도 전원을 공급하므로 **USB 연결 끊김과 보드 전원 상실의 복합 사건**입니다. 재연결 후 재열거·IDCODE `02b050dd` 재확인·정상 `echo_memory` SRAM 이미지 복원을 거쳤고, 새 태그를 사용한 65,536바이트 정확 에코는 PASS였습니다. 보드 전원을 유지한 USB 단독 장애나 네이티브 write 실행 중 분리를 입증한 것은 아닙니다. 과거 원본 엔진 결과는 출처 기록이지 이 통합의 인증이 아닙니다. 이 제한된 UART 구현 범위의 최종 아키텍처·QA·수락 리뷰는 통과했습니다. 릴리즈 완료·특정 버전 수록을 뜻하지 않습니다.

[`tests/test_hardware.py`](tests/test_hardware.py)의 실장비 수락 테스트는 기본적으로 건너뛰며, 바이트 에코(루프백) 동작을 하는 임의의 JTAG UART 디자인이 로드된 보드에 대해 `JUART_RUN_HARDWARE=1`을 명시적으로 설정해야 실행됩니다. 지원되는 Windows/Linux 벤더 스택에서 `juart-cli`는 표준 Intel/Altera JTAG UART IP를 제공하는 호환 FPGA 디자인과 통신할 수 있습니다. 내장 예제는 위 DE0-CV 디바이스를 대상으로 합니다. 이 기존 검증은 새 macOS 백엔드의 실장비 통과를 뜻하지 않습니다. 이번 macOS 하드웨어 검증 캠페인에서는 `Ctrl+D`를 포함한 모든 경로의 `0x04` 전송과 플래시 쓰기를 금지합니다. 일반 제품의 `Ctrl+D` → `0x04` 동작은 바뀌지 않습니다.

macOS에서는 `JUART_RUN_MACOS_MEMORY=1 JUART_MACOS_MEMORY_INSTANCE=<name> uv run pytest -q tests/test_macos_memory_hardware.py`가 별도의 선택적 메모리 왕복 테스트입니다. 실제 UART를 쓰는 Session을 통해 인스턴스를 `.mif`와 `.hex`로 읽고, 모든 워드를 반전한 내용을 써서 다시 읽어 비교한 뒤, 원래 내용을 복원해 확인합니다. FPGA를 프로그래밍하지 않습니다.

## 릴리즈 (관리자)

CI는 잠금 파일 고정 설치, Ruff, Windows/Linux/macOS 테스트, 빌드한 패키지의 pip/uv 설치 검증을 수행합니다. 호스팅 CI에서는 실장비 FPGA 테스트를 실행하지 않습니다.

최초 설정:

1. 워크플로를 `main`에 push하고 저장소 Settings → Environments에서 **`pypi`** 환경을 만듭니다. 지원되는 경우 승인 보호도 설정합니다.
2. [PyPI Publishing](https://pypi.org/manage/account/publishing/)에서 **pending publisher**를 등록합니다: 프로젝트 `juart-cli`, 소유자 `snowykr`, 저장소 `juart-cli`, 워크플로 파일명 **`publish.yml`**, 환경 **`pypi`**. 이미 PyPI 프로젝트가 있다면 해당 프로젝트의 trusted publisher를 설정합니다. API 토큰 secret은 필요 없습니다.

릴리즈 절차(전체 절차는 [RELEASING.md](https://github.com/snowykr/juart-cli/blob/main/RELEASING.md)에 있습니다):

1. `pyproject.toml`과 `src/juart/__init__.py`의 버전을 동일하게 변경하고 `uv lock`을 실행합니다. `CHANGELOG.md`의 `## [Unreleased]` 섹션 이름을 `## [<버전>] - <날짜>`로 바꾸고 그 위에 빈 `## [Unreleased]`를 새로 둔 뒤, 이 변경을 `main`에 반영합니다. `X.Y.Z` 또는 `X.Y.Zrc1` 같은 사전 릴리즈 버전을 사용합니다.
2. **Actions → Prepare release → Run workflow**를 `main`에서 실행합니다. 검증을 통과하면 해당 커밋을 대상으로 `v<버전>` 초안을 만들고, 릴리즈 노트는 changelog의 해당 버전 섹션에서 가져옵니다. 그 섹션이 없거나 비어 있으면 워크플로가 멈춥니다. 기존 태그는 재사용하지 않습니다.
3. 초안을 검토하고 직접 **Publish release**를 누릅니다. **Publish release** 워크플로가 태그·버전·main 이력을 확인하고 CI를 다시 실행한 뒤, 검증된 wheel/sdist를 OIDC로 PyPI에 게시합니다. 같은 파일과 `SHA256SUMS`를 GitHub 릴리즈에도 첨부합니다.

초안 생성만으로 PyPI에 게시되지는 않습니다. `GITHUB_TOKEN`을 사용하는 다른 워크플로가 릴리즈까지 게시하면 후속 게시 워크플로가 트리거되지 않으므로, 최종 게시는 직접 수행합니다. 저장소가 비공개여도 PyPI 패키지는 공개되며 게시한 버전은 덮어쓸 수 없습니다. 일부 파일만 업로드된 실패는 PyPI 상태를 확인한 뒤 처리해야 하며, 기존 파일을 자동으로 건너뛰지 않습니다. GitHub 첨부만 실패했다면 성공한 PyPI 작업이 아니라 실패한 첨부 작업만 재실행합니다.

첫 게시가 성공하면 사용자는 `pip install juart-cli` 또는 `uv tool install juart-cli`로 설치하고 `juart`를 실행할 수 있습니다. Windows/Linux의 Quartus·케이블 드라이버와 macOS의 Homebrew 네이티브 라이브러리는 별도 설치가 필요합니다. macOS 통합은 현재 소스와 새로 빌드한 패키지 기준이며, 이 변경으로 새 릴리즈가 게시되지는 않습니다.

## 문서

- **사용자 가이드 / 운영 런북**
  - [English (`docs/user-guide.en.md`)](docs/user-guide.en.md)
  - [日本語 (`docs/user-guide.ja.md`)](docs/user-guide.ja.md)
  - [한국어 (`docs/user-guide.ko.md`)](docs/user-guide.ko.md)

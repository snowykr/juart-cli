[English](user-guide.en.md) | [日本語](user-guide.ja.md) | [한국어](user-guide.ko.md) · [README로 돌아가기](../README.ko.md)

# juart 운영 런북 및 사용자 가이드

`juart-cli`(직접·버퍼 전송, 정확한 HEX 입출력, 셸 전환, 선택적 JSONL 로깅을 지원하는 대화형 JTAG UART 터미널)의 설치, 연결, 일상 운영, 장애 복구 및 실장비 검증 절차를 정리한 운영 런북입니다.

---

## 1. 사전 점검 및 환경 구성

### 1.1 작업 환경 사전 체크리스트

하드웨어 연결 전 다음 항목을 확인하세요.

- [ ] **Python 3.12 이상(64-bit)** 이 설치되어 있으며 네이티브 라이브러리 아키텍처와 일치함(Quartus: Windows x64 / Linux x64, macOS: arm64 / x86_64 Homebrew).
- [ ] **[`uv`](https://docs.astral.sh/uv/)**(권장) 또는 기본 **`pip` + `venv`** 가 `PATH`에서 실행 가능함.
- [ ] **Windows/Linux**: **Quartus**(또는 **Quartus Programmer**), JTAG 서버 및 케이블에 맞는 OS 드라이버가 설치되어 있음.
- [ ] **macOS**: Python과 같은 아키텍처의 Homebrew로 `brew install libftdi libusb`를 실행함. 직접 USB 접근 권한이 있으며 다른 OS 드라이버·도구가 케이블을 점유하지 않음(UART 연결에 Quartus·JTAG 서버 불필요). macOS에서 메모리 명령을 쓰려면 tkinter를 통한 Tcl이 포함된 Python도 필요함(§1.3).
- [ ] **FPGA에 JTAG UART 디자인이 이미 로드되어 있음**.

> **범위 경계**: `juart-cli`에는 예제 Tcl 스크립트와 FPGA 디자인 소스가 포함되지만, Quartus 도구, 벤더 DLL/공유 라이브러리와 IP 구현, 케이블 OS 드라이버는 별도로 설치해야 합니다. macOS의 Homebrew 라이브러리도 별도 설치해야 하며, wheel/sdist에는 자체 Python 모듈은 포함하지만 네이티브 dylib나 미리 빌드한 FPGA 비트스트림은 포함하지 않습니다. Python 포크 패키지나 별도 Python 바인딩에 의존하지 않고 자식 워커에서만 표준 `ctypes`로 라이브러리를 로드합니다. macOS 통합은 현재 소스와 새로 빌드한 패키지 기준이며 이번 변경으로 새 릴리즈를 게시하지 않습니다. `juart`는 이미 구성된 FPGA를 사용하며 FPGA 프로그래밍이나 플래시 쓰기를 자동으로 수행하지 않습니다. 외부 명령·Tcl 스크립트는 사용자 권한으로 하드웨어 상태를 변경할 수 있으며 샌드박스로 제한되지 않습니다.

### 1.2 프로젝트 설치 및 로컬 스모크 점검

저장소 루트에서 실행합니다.

#### 방법 A: `uv` 사용 (권장)

`uv.lock`이 모든 Python 의존성을 고정합니다.

```bash
uv sync --dev
uv run juart --help
uv run juart --list-drivers
uv run pytest
uv run ruff check .
```

- 배포용 wheel 및 소스 아카이브를 빌드하려면 `uv build`를 실행하세요.

#### 방법 B: `pip` 사용 (`uv` 없이 구성)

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

- `pip` 환경에서 개발·테스트 도구를 설치하려면 `pip install --group dev -e .`(pip 25.1 이상) 또는 `pip install pytest pytest-asyncio ruff`를 실행하세요.
- `uv` 없이 wheel / sdist 패키지를 빌드하려면 `pip install build && python -m build`를 실행하세요.

> **명령 실행 참고**: `juart`와 `python -m juart`는 동일한 진입점을 실행합니다. 아래 섹션의 예제는 `uv run juart ...`로 표기하지만, `pip`로 설치한 경우 `.venv`를 활성화(PowerShell: `.venv\Scripts\Activate.ps1`, Linux: `source .venv/bin/activate`)한 뒤 `juart ...` / `python -m juart ...`를 직접 실행하거나 `.venv\Scripts\juart.exe` / `.venv/bin/juart` 경로로 호출하세요.

### 1.3 선택 사항: 인시스템 메모리 환경 구성

Windows/Linux에서는 Quartus로 메모리 명령을 실행합니다. macOS에서는 `--driver macos`(macOS 기본값)가 `:memeset` / `:memget`과 별칭 `:mset` / `:mget`을 Quartus 없이 네이티브로 실행하며, 내장 `memset.tcl` / `memget.tcl`, 안전 검사, UART 처리 방식은 Windows/Linux와 같습니다(SOP 4). `macos` 드라이버에서는 `--quartus-root`를 쓸 수 없으며, 환경의 `QUARTUS_ROOTDIR`는 무시합니다.

**macOS Tcl 요구 사항**: `juart`를 실행하는 Python에 tkinter를 통한 Tcl이 포함되어 있어야 합니다. uv가 관리하는 Python(예: 소스 체크아웃에서 `uv run juart`)에는 포함되어 있습니다. Homebrew Python을 쓴다면 대응하는 `python-tk` formula를 설치하는 방법도 있습니다. 간단히 확인하는 방법:

```bash
python -c "import tkinter; tkinter.Tcl()"
```

Tcl이 없으면 메모리 명령은 사전 검사에서 `this Python has no Tcl (tkinter) for memory scripts; run juart with a Python that includes tkinter, such as a uv-managed Python`를 출력하고 실패하며, UART 연결은 그대로 유지됩니다.

메모리 명령에는 호환되는 메모리 지원 FPGA 디자인이 필요하며, Windows/Linux에서는 별도로 설치한 Quartus **`quartus_stp`**도 필요합니다. 기본 **`memset.tcl` / `memget.tcl`** 스크립트는 소스 트리의 `src/juart/examples/scripts/`, 설치된 패키지의 `juart/examples/scripts/`에 포함됩니다. 기존 강의 자료나 별도 스크립트 다운로드 없이 실행할 수 있습니다.

```bash
juart
```

`--hdl-dir`는 검토한 사용자 스크립트를 사용할 때만 지정하는 **선택적 재정의 옵션**입니다. 네이티브 Windows Python에서는 **Windows 네이티브 경로**를 사용하세요.

```powershell
juart --hdl-dir "C:/my scripts"
```

Cygwin에서는 Cygwin Python이 아닌 **네이티브 Windows Python** 환경의 `juart` 실행 파일을 사용하세요. 사용자 스크립트 디렉터리를 지정할 때만 경로를 변환합니다.

```bash
juart --hdl-dir "$(cygpath -w /path/to/my-scripts)"
```

macOS에서는 POSIX 경로를 지정합니다.

```bash
juart --hdl-dir ~/my-scripts
```

macOS의 사용자 스크립트도 Quartus 인시스템 메모리 Tcl 명령 `get_hardware_names`, `get_device_names`, `get_editable_mem_instances`, `begin_memory_edit`, `end_memory_edit`, `read_content_from_memory`, `write_content_to_memory`, `save_content_from_memory_to_file`, `update_content_to_memory_from_file`(`-timeout` 옵션 포함)과 `qexit -success` / `qexit -error`(`quartus_stp`와 같이 종료 상태 0 / 3)를 똑같이 사용합니다. macOS에서 쓸 수 있는 것은 이 명령들과 메시지를 출력하는 `post_message`입니다. `package require ::quartus::insystem_memory_edit`는 성공하지만, 그 밖의 Quartus Tcl 패키지와 명령, `quartus(version)` 같은 변수는 없습니다. 스크립트는 Python 설치에 포함된 Tcl(8.6 또는 9.0)에서 실행되며, 케이블 이름은 `--list-cables`가 표시하는 형식입니다. macOS에서 `begin_memory_edit`는 해당 장치에서 가장 최근에 `get_editable_mem_instances`가 돌려준 목록과 다른 인스턴스를 거부합니다. 또 각 데이터 명령은 데이터 전송 직전에 해당 메모리 노드의 정보를 다시 읽고(확인한 보드에서 약 50 ms), 편집 중에 인스턴스가 바뀌었으면 실행하지 않습니다. 메모리 명령이 데이터를 전송하는 도중의 FPGA 재구성은 이 확인 범위 밖이므로, 메모리 명령 실행 중에는 FPGA를 재구성하지 마세요. 사용자 스크립트가 사용자 권한으로 실행되는 신뢰 대상 코드라는 점도 같습니다(SOP 4).

메모리 파일 인수는 **Python을 실행하는 OS의 네이티브 경로** 또는 해당 프로세스의 현재 작업 디렉터리 기준 상대 경로여야 합니다. Windows Python은 `/cygdrive/...` 파일 경로를 직접 사용할 수 없으므로 명령에 입력하기 전에 변환하세요. 공백이 있는 파일명이나 경로는 따옴표로 감싸세요. `--shell` 설정은 이 경로 규칙을 바꾸지 않습니다.

### 1.4 번들 FPGA 예제 복사 및 빌드

이 리소스는 현재 소스와 새로 빌드한 패키지에 포함됩니다. 기존 PyPI 0.2.0에는 아직 없으므로, 이 체크아웃에서는 아래 `juart` 대신 `uv run juart`를 실행하세요.

wheel과 sdist에는 스크립트와 FPGA 디자인 소스가 포함됩니다. `--copy-examples DIR`는 번들 트리를 **새 디렉터리**로 복사한 뒤 종료하며, Quartus를 로드하거나 하드웨어를 요구하지 않습니다. 이미 존재하는 출력 디렉터리는 거부합니다. 예제 대상은 **DE0-CV, Cyclone V 5CEBA4F23C7**입니다. `echo`는 JTAG UART 바이트 에코를 제공하고, `echo_memory`는 기존 메모리 명령용 메모리 인스턴스를 추가합니다. 다른 보드는 디바이스와 핀 설정을 맞춰야 합니다.

```bash
juart --copy-examples my-examples
cd my-examples/fpga
quartus_sh -t build.tcl echo
# 또는 메모리가 있는 UART 에코 예제 빌드:
quartus_sh -t build.tcl echo_memory
```

빌드하려면 Cyclone V 디바이스 지원과 필요한 벤더 IP를 갖춘 **별도 Quartus 설치**가 필요하며, `quartus_sh`가 `PATH`에 있어야 합니다. 복사만 할 때는 이 도구들이 필요하지 않습니다. 연결 전에 Quartus Programmer로 생성된 `.sof`를 해당 보드에 수동으로 로드하세요. 복사·빌드 명령은 하드웨어 프로그래밍이나 플래시 쓰기를 자동 실행하지 않습니다. FPGA 디자인 소스는 허가를 받아 재배포하며 기존 저작권·출처 표기를 유지해야 합니다. 벤더 IP 구현에는 프로젝트의 MIT 라이선스가 아닌 해당 벤더 라이선스가 적용됩니다.

---

## 2. 대상 탐색 및 연결 절차

### 2.1 드라이버 파일 검증 및 케이블 열거

기본 `--driver auto`는 Darwin에서 자체 `macos` 드라이버를, 지원하는 Windows/Linux에서 `quartus`를 선택합니다. 명시한 드라이버가 플랫폼과 호환되지 않으면 오류를 표시하며 대체 드라이버로 연결하지 않습니다. 열거와 연결은 같은 선택 규칙을 사용합니다. 아래 Windows/Linux 경로 예시는 실제 Quartus 설치 디렉터리로 바꿔 실행하세요.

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
# macOS — Python과 아키텍처가 일치하는 Homebrew 사용
brew install libftdi libusb
uv run juart --list-drivers
uv run juart --list-cables
```

macOS는 기본적으로 다음 절대 경로의 라이브러리를 사용합니다. 다른 위치의 라이브러리를 쓰려면 환경 변수 `JUART_LIBFTDI`와 `JUART_LIBUSB`에 각 dylib의 절대 경로를 지정하세요. 일반 `PATH` / `DYLD` 검색이나 작업 디렉터리의 라이브러리로 대체하지 않습니다.

| Python 아키텍처 | libftdi1 | libusb |
| --- | --- | --- |
| arm64 | `/opt/homebrew/opt/libftdi/lib/libftdi1.dylib` | `/opt/homebrew/opt/libusb/lib/libusb-1.0.dylib` |
| x86_64 | `/usr/local/opt/libftdi/lib/libftdi1.dylib` | `/usr/local/opt/libusb/lib/libusb-1.0.dylib` |

정상 확인 기준:
1. `--list-drivers`는 `quartus`와 `macos` 두 행을 기존 탭 구분 필드(드라이버, 가용 상태, 상세)로 출력합니다. 현재 플랫폼과 필수 파일 메타데이터만 확인하며 라이브러리를 로드하거나 USB를 스캔하지 않습니다. `auto`는 선택 규칙이지 별도 행이 아닙니다. `available`은 파일 수준의 준비 상태일 뿐 실제 로드·권한·연결 성공을 보장하지 않습니다. macOS 자식 워커가 파일을 다시 확인하고 로드하며, 아키텍처 및 종속 라이브러리는 OS 로더가 최종 검사합니다.
2. `--list-cables`는 전역 잠금을 확보한 격리 워커로 하드웨어를 탐색하고 정확한 식별자를 한 줄에 하나씩 출력합니다(Windows/Linux는 Quartus, macOS는 직접 USB). `--help`, `--version`, `--copy-examples`는 네이티브 의존성 없이 실행할 수 있습니다.

### 2.2 실행 및 대상 지정

- **케이블·디바이스·UART 인스턴스가 유일한 경우**:
  ```powershell
  uv run juart
  ```
- **Windows/Linux 명시적 대상 지정**(지원되는 대상 중 하나를 선택하는 경우):
  ```bash
  uv run juart --cable "USB-Blaster [USB-0]" --device 1 --instance 0
  ```
  - `--cable`: `--list-cables`가 출력한 정확한 문자열.
  - `--device`: JTAG 체인의 1부터 시작하는 디바이스 번호.
  - `--instance`: 탐색이 보고하는 JTAG UART 런타임 ID(`0`–`255`).

macOS의 정확한 케이블 형식은 `usbblaster:<pid4hex>:<bus>:<address>:<serialUTF8hex-or-dash>`입니다. PID는 4자리 16진수, bus/address는 10진수, serial은 UTF-8 바이트의 16진수(없으면 `-`)입니다. 형식을 정규화해 임의로 고치지 말고 현재 `--list-cables`의 값을 그대로 사용하세요. 재연결하면 bus/address가 바뀔 수 있습니다. 오래된 식별자는 실패하며 순서나 serial을 기준으로 다른 장치로 자동 연결하지 않습니다. serial이 없거나 중복되어도 bus/address가 다른 케이블은 구별하며, 전체 식별 튜플이 중복되면 거부합니다.

macOS `--device`는 양수로, TDO에 가장 가까운 디바이스가 `1`입니다. `--instance`는 실제 런타임 ID `0`–`255`로 `0`과 비연속 값을 포함하며, HDL에서 요청한 ID·허브 주소·목록 인덱스가 아닙니다. 다음 예시의 케이블은 반드시 현재 열거 결과로 교체하세요.

```bash
uv run juart --driver macos --cable 'usbblaster:6001:1:2:-' --device 1 --instance 0
```

macOS에서 선택자를 생략하면 일치하는 지원 대상이 유일한 경우에만 선택합니다. 명시적으로 지정해도 실제 탐색 검증을 생략하지 않습니다. `--device`를 명시하면 해당 디바이스만 스캔합니다. 스캔한 디바이스의 불완전한 스캔, 모호한 대상 또는 중복 런타임 ID는 거부합니다. 중첩 계층은 지원하지 않습니다. 실장비 확인 범위는 DE0-CV(5CEBA4F23C7)·USB-Blaster I(serial `91d28408`)·macOS arm64 구성입니다(§7.4). 임의의 하드웨어·토폴로지 지원을 뜻하지 않습니다.

Windows/Linux에서 탐색 결과가 모호하거나 불완전하면 동일한 Quartus 설치의 `jtagconfig`로 체인을 직접 점검하세요.

```bash
jtagconfig --debug
```

### 2.3 시작 동작 및 워커 격리

- **시작 시 장치가 없는 경우**: CLI는 `DISCONNECTED` 상태로 열린 채 유지되므로 명령 입력, 로그 설정, `:!` 실행 후 나중에 `:c`(`:connect`)로 연결할 수 있습니다.
- **Quartus 격리**: Windows/Linux의 모든 벤더 호출(`jtag_client` / `jtag_atlantic`)은 별도 워커 프로세스(`_quartus_worker`)에서 제한된 타임아웃(기본 3초)으로 실행됩니다. 벤더가 수락한 바이트 수를 `flush()` **이전**에 부모에 보고하므로 flush가 멈춰도 확인된 수락 증거를 보존합니다.
- **macOS 격리**: 자체 전용 자식 워커에서만 `ctypes`로 `libftdi1`과 `libusb`를 로드·유지하며, 유한한 네이티브 호출·USB 교환·작업 기한을 적용합니다. CLI 프로세스가 끝나면 네이티브 호출이 돌아오지 않더라도 워커가 약 5초 뒤 스스로 종료해 공유 리스를 해제합니다. RX/TX를 독립적으로 처리하고 대기열에 넣은 바이트가 아닌 하드웨어가 확인한 수락 접두부만 보고합니다.
- **실패와 재전송**: 타임아웃이나 워커 장애에서는 확인된 수락 바이트 수와 전송 불확실성을 보고하고 종료·회수를 진행합니다. 부분 수락 또는 불확실한 나머지를 재연결 후 자동 재전송하지 않습니다. 워커 재시작은 FPGA FIFO 리셋이 아니므로 장치 상태를 별도로 확인하세요.
- **단일 대상과 점유**: 같은 OS 계정·상태 디렉터리에서는 전역 잠금으로 한 `juart`만 하드웨어를 소유합니다. 탐색부터 연결 수명 전체에 걸쳐, 워커 종료·회수가 확인될 때까지 잠금을 유지합니다. macOS는 전역 잠금 뒤에 원본 엔진 호환 케이블 잠금을 확보하며, 고정 VID와 PID/bus/address를 키로 사용합니다(serial은 선택 메타데이터일 뿐). 따라서 같은 케이블을 쓰는 원본 엔진 소비자와도 충돌을 감지합니다. 다른 도구나 OS 드라이버 모두가 이 잠금에 참여하는 것은 아니므로 USB 점유·권한도 확인하세요. 형제 UART는 동시 공유하지 않고 반드시 연결 해제·해제 완료 후 순차 선택합니다. 해제가 확인되기 전에는 `:!` 셸을 열지 않습니다. 잘못되었거나 정리되지 않은 기존 소유권 기록을 삭제해 차단을 우회하지 마세요.

---

## 3. 터미널 및 셸 런타임 플레이북

`:!`에 사용할 셸 선택(`--shell` / `COMSPEC` / `SHELL`)과 Python 런타임은 독립적입니다. 지원하는 셸은 `cmd`, `powershell`, `pwsh`, `sh`, `bash`, `zsh`, `dash`, `ksh`, `fish`, `csh`, `tcsh`입니다. macOS와 Linux에서는 그 밖의 셸도 사용할 수 있습니다. `:!`만 입력하면 해당 셸이 열리고, `:! <command>`는 `/bin/sh -c`로 실행합니다.

### 3.1 네이티브 Windows (PowerShell, CMD, Git Bash)

네이티브 Windows x64 Python과 Windows용 Quartus(`bin64`)를 함께 사용합니다.

```powershell
# :!에 PowerShell 명시 지정
uv run juart --shell powershell.exe

# :!에 Git Bash 명시 지정
uv run juart --shell "C:\Program Files\Git\bin\bash.exe"
```

### 3.2 Cygwin Bash 및 Mintty

**네이티브 Windows** 가상 환경의 `python.exe`를 실행하고 `cygpath -w`로 Cygwin Bash를 명시 지정하세요.

```bash
/cygdrive/c/path/to/juart-cli/.venv/Scripts/python.exe -m juart --shell "$(cygpath -w /bin/bash)"
```

- Cygwin은 일반적으로 셸 프로파일을 통해 자체 `PATH`를 구성합니다.
- 프로파일 없는 검증용 셸에서는 해당 프로세스의 `PATH` 앞에 `/usr/bin:/bin`을 추가해 Cygwin 도구가 우선 해석되도록 하세요. **Windows 사용자/시스템 `PATH`는 변경하지 마세요.**
- 검증 완료 환경: Cygwin Bash, Cygwin PTY, 숨겨진 Mintty 창에서 네이티브 Windows Python 실행(Mintty 검증은 프로그래밍 방식 키 입력 사용).

### 3.3 WSL (Windows Subsystem for Linux)

일관된 런타임 조합 중 하나를 선택하고 해당 경로로 실제 통신을 확인하세요.

1. **Windows 상호 운용(Interop)**: WSL에서 네이티브 Windows Python(`.venv/Scripts/python.exe`)과 Windows Quartus `bin64` 호출.
2. **WSL 내 네이티브 Linux**: Linux x64 Python + Linux Quartus(`linux64`) + 동작하는 USB 포워딩 또는 JTAG 서버 연결 사용:
   ```bash
   uv run juart --quartus-root /opt/intelFPGA/quartus --shell /bin/bash
   ```

---

## 4. 동작 모드, 상태 표시줄 및 명령 레퍼런스

### 4.1 상태 표시줄 읽기

인라인 상단 상태 줄에 실시간 세션 상태가 표시되며, 스크롤되는 `[RX]` / `[juart]` 출력과 분리되어 편집 줄을 방해하지 않습니다.

```text
[connected] [buffer] [TRANSMIT] [pending 12 bytes] [log on] [view text]
```

| 항목 | 값 / 의미 |
| --- | --- |
| 연결 상태 | `disconnected`, `connecting`, `connected`, `disconnecting`, `error` |
| 전송 모드 | `direct`(초기 모드) 또는 `buffer` |
| 입력 컨텍스트 | `TRANSMIT`, `COMMAND`, `SHELL` |
| 대기 바이트 수 | 로컬 텍스트 버퍼에 보관 중인 바이트 수(`0`–`4096`) |
| 전송 중 배지 *(전송 중에만 표시)* | `[sending <accepted>/<requested>]` |
| 로깅 상태 | `log on` 또는 `log off` |
| 수신 표시 형식 | `view text` 또는 `view hex` |

### 4.2 명령 및 단축키 표

어느 전송 모드에서나 `:`를 누르면 `COMMAND` 컨텍스트로 전환됩니다(`Esc`로 취소하고 대기 중인 버퍼 복원).

| 명령 / 키 | 동작 |
| --- | --- |
| `:direct`, `:buffer` | 전송 모드 전환. `:direct`로 돌아가기 전에 대기 중인 버퍼를 전송하거나 비워야 합니다. |
| `:c` / `:connect` | 대상 UART에 연결합니다. |
| `:d` / `:disconnect` | CLI와 대기 중인 버퍼를 유지한 채 UART 점유를 해제합니다. |
| `:r` / `:reconnect` | 연결 해제 후 다시 연결합니다. |
| `:s` / `:status` | `shell`과 `last_error`를 포함한 전체 상태를 출력합니다. |
| `:i` / `:info` | 드라이버, 확정된 `cable` / `device` / `instance`, 상태, 워커 PID를 출력합니다. |
| `:h` / `:help` | 터미널 내 명령·키 도움말을 표시합니다. |
| `:q` / `:quit`, `Ctrl+C` | UART 리소스를 해제하고 대기 버퍼를 폐기(바이트 수 안내)하며 로그를 플러시·종료한 뒤 나갑니다. 메모리 작업 중 `Ctrl+C`는 프로그램 종료 없이 작업만 취소합니다. |
| `:hex <pairs>` | 공백 구분 2자리 HEX(1~4096바이트)를 CR/LF 없이 그대로 전송(빈 버퍼 및 유휴 연결 필요). |
| `:memset <instance> <filename>` / `:mset <instance> <filename>` | 기존 입력 파일에서 메모리에 기록합니다. 확장자는 소문자 `.mif` 또는 `.hex`여야 하며 인스턴스 이름은 정확히 일치해야 합니다(와일드카드 불가). `:memeset`도 사용할 수 있습니다. |
| `:memget <instance> <filename>` / `:mget <instance> <filename>` | 메모리를 새 출력 파일로 덤프/읽기합니다. 확장자는 소문자 `.mif` 또는 `.hex`여야 하며 기존 출력 파일은 거부합니다. 인스턴스 이름은 정확히 일치해야 합니다(와일드카드 불가). |
| `:view text`, `:view hex` | 수신 표시 전환(`text`는 비출력/제어 바이트를 `\xNN`으로 이스케이프, `hex`는 대문자 16진 출력). |
| `:log start <path>` | 새 JSONL 로그 파일을 배타적으로 생성해 기록 시작(공백 포함 경로는 `:log start "path with spaces.jsonl"`처럼 따옴표 사용). |
| `:log stop` | 로그를 플러시하고 닫으며 마지막 기록 시퀀스 및 미기록 건수를 보고합니다. |
| `:! <command>`, `:!` | `DISCONNECTED` 상태에서 셸 명령 실행 또는 대화형 셸 열기. 복귀 시 편집 상태를 유지합니다. |
| `::` | 리터럴 콜론(`:`)을 전송(`direct`) 또는 삽입(`buffer`). |
| `Esc` | `COMMAND`에서 명령 취소, `buffer` 편집 중에는 대기 중인 입력 줄 전체 삭제. |
| `Backspace`, `Delete`, `←`/`→`, `Home`/`End` | `buffer` / `COMMAND` 편집 및 커서 이동. `direct`에서 `Backspace`는 `0x08` 전송. |
| `Tab`, `↑`/`↓` *(`COMMAND` 중)* | 명령/하위 명령 자동 완성 및 세션 로컬 이력 탐색(최근 100개, `:!`/`:hex`/`:log` 및 별칭을 포함한 메모리 명령 제외). |

### 4.3 정확한 바이트 전송 규칙 (`direct` vs. `buffer`)

| 입력 | `[direct]` 모드 | `[buffer]` 모드 |
| --- | --- | --- |
| 출력 가능 ASCII (`0x20`–`0x7E`) | 즉시 전송(로컬 TX 에코 꺼짐) | 커서 위치에 삽입(최대 4096바이트) |
| `Tab` | `0x09` 즉시 전송 | 버퍼에 삽입(`0x09`) |
| `Enter` | CR(`0x0D`) 즉시 전송 | 편집된 바이트**만** 전송(CR/LF 미추가). 빈 버퍼 유휴 상태의 `Enter`는 연결 해제 중에도 아무것도 전송하지 않음. |
| `Backspace` | `0x08` 즉시 전송 | 커서 앞 문자 삭제 |
| `Ctrl+D` | `0x04` 즉시 전송 | 무시(편집기 변경 없음) |
| 명시적 CR / LF | `Enter`가 CR 전송, LF는 `:hex 0a` | 장치 프로토콜이 종단 문자를 요구하면 `:hex 0d` 또는 `:hex 0a` 명시 전송 |
| 한 줄 ASCII/Tab 붙여넣기 | `:` 명령 전환 규칙 적용 | `:` 명령 전환 규칙 적용 |
| 여러 줄 / 제어 문자 포함 붙여넣기 | 전체 일괄 거부 | 전체 일괄 거부 |

- **연결 해제 중 편집**: `DISCONNECTED` 상태에서 `buffer` 모드에 입력한 내용은 `:connect` 이후에도 유지되며, 연결 후 `Enter`를 새로 눌러야 전송됩니다.
- **전송 중 잠금**: 버퍼 또는 HEX 전송이 진행되는 동안에는 전송이 정산될 때까지 버퍼 편집, 추가 전송, 모드 전환이 잠깁니다.

### 4.4 장치 프로토콜 참고 사항 (바이트 에코 및 제어 바이트 예시)

`juart-cli`는 선택한 드라이버가 지원하는 표준 Intel/Altera JTAG UART IP 구성과 통신하며, 바이트 해석은 로드된 디자인에 따라 달라집니다. macOS에서는 중첩 계층을 지원하지 않으며 모든 FPGA 디자인과의 호환성을 보장하지 않습니다. 예를 들어 2자리 7-세그먼트 HEX 표시기가 달린 일반적인 바이트 에코 디자인에서는 다음과 같이 동작합니다.
- `direct` 모드에서 `Ctrl+D`(`0x04`)를 전송하면 FPGA 애플리케이션이 EOT/정지 상태에 들어갈 수 있습니다(이 경우 보드의 리셋 버튼, 예: `KEY[1]` 등으로 애플리케이션과 UART/FIFO를 리셋해야 합니다).
- `buffer` 모드에서 `abc`를 전송하면 정확히 `61 62 63`이 전송됩니다. 7-세그먼트 표시기가 **마지막으로 수신한 1바이트**만 표시하는 설계라면 전체 문자열이 아니라 `63`이 남고, 이어서 CR을 명시적으로 전송(`:hex 0d` 또는 `direct` 모드 `Enter`)하면 표시가 `0D`로 바뀝니다.

---

## 5. 표준 운영 절차 (SOP)

### SOP 1: 세션과 초안을 유지한 채 FPGA 재프로그래밍하기

`quartus_pgm` 등 외부 프로그래머에 JTAG 접근 권한을 넘길 때의 표준 절차입니다.

1. *(선택)* `:buffer` 모드에 작성 중인 입력이 있어도 그대로 보존됩니다.
2. JTAG UART 점유를 해제합니다.
   ```text
   :d
   ```
   상태 표시줄이 `[disconnected]`인지 확인합니다.
3. 셸 전환으로 외부 프로그래머를 실행합니다(대화형 셸은 `:!`만 입력).
   ```text
   :! quartus_pgm -c "USB-Blaster [USB-0]" -m JTAG -o "p;path/to/design.sof"
   ```
   자식 셸이 실행 중일 때 `Ctrl+C`는 `juart`가 아닌 자식 프로세스로 전달됩니다.
4. 셸 종료 메시지(`[juart] Shell exited with status 0.`)를 확인합니다. 기존 모드와 대기 버퍼가 자동 복원되며 **자동 재전송은 일어나지 않습니다**.
5. UART에 다시 연결합니다.
   ```text
   :c
   ```
6. 전송할 준비가 되면 의도적으로 `Enter`를 눌러 보존된 버퍼를 전송합니다.

### SOP 2: 구조화 JSONL 통신 로그 기록하기

1. **존재하지 않는 새 파일 경로**로 로깅을 시작합니다(기존 파일을 덮어쓰지 않도록 배타적 생성 `'x'` 모드 사용).
   ```text
   :log start "logs/run-01.jsonl"
   ```
   상태 표시줄에 `[log on]`이 표시되는지 확인합니다.
2. UART 통신을 수행합니다. 각 JSONL 줄에는 UTC 마이크로초 `timestamp`, 세션 단조 증가 `sequence`, `event`, `driver`, `target`(`cable`, `device`, `instance`)가 기록됩니다.
   - `state`: `state`, `code` (상태 전이 및 `log_started`)
   - `tx`: `data` (드라이버가 수락한 송신 바이트의 소문자 HEX)
   - `rx`: `data` (수신된 원시 바이트의 소문자 HEX)
   - `send_result`: `requested`, `accepted`, `uncertain`
3. 로그를 플러시하고 닫습니다.
   ```text
   :log stop
   ```
   `Log stopped: last sequence N, unwritten 0.` 메시지를 확인합니다.

> **보안 및 보관 주의**:
> - `tx`/`rx`에는 장치 트래픽의 민감 데이터가 포함될 수 있으므로 로그 보관·권한·삭제는 직접 관리하세요.
> - 편집기 초안, 명령 이력, 셸 명령 원문은 로그에서 **제외**됩니다.
> - `:!`, `:hex`, `:log`, `:memeset` / `:mset`, `:memget` / `:mget` 명령은 세션 내 명령 이력에도 저장되지 않으며 메모리 파일 경로도 이력에 남지 않습니다.

### SOP 3: `:hex`로 바이너리 프레임 전송하기

1. `[connected]`, 유휴 상태, `pending 0 bytes`인지 확인합니다(대기 입력이 있으면 `Esc`로 비움).
2. 공백으로 구분된 2자리 HEX 바이트(1~4096바이트)를 전송합니다.
   ```text
   :hex 61 62 63 0d
   ```
3. *(선택)* `:view hex`로 전환하면 응답 바이트를 ASCII 해석 없이 그대로 확인할 수 있습니다.

### SOP 4: 인시스템 메모리 덤프, 기록 및 읽기 확인

이 절차는 Windows/Linux Quartus와 네이티브 macOS 드라이버에 똑같이 적용됩니다. macOS 메모리 도구는 격리된 자식 프로세스에서 실행되고, UART와 같은 juart 공통 하드웨어 잠금을 보유합니다.

**macOS 확인 범위**: USB-Blaster로 연결한 DE0-CV Cyclone V 5CEBA4F23C7(IDCODE `0x02B050DD`)에서 실장비로 확인했습니다. 대상은 런타임에 수정 가능한 2·7·8·32·40비트 폭의 RAM 인스턴스, `.mif`와 `.hex`, Quartus 25.1std 덤프 및 디자인 자체의 UART 읽기 결과와 대조한 전체·부분·오프셋 읽기/쓰기, 사용자 `--hdl-dir` 스크립트, 타임아웃·취소 후 복구입니다. SLD 노드 버전 1과 2의 메모리 노드를 지원합니다(최신 Quartus는 버전 2를 생성). 버전 0 메모리 노드가 포함된 디자인은 최신 Quartus로 다시 빌드하라는 메시지와 함께 받지 않습니다. 이 보드에서 측정한 속도는 32비트 워드 기준 읽기 약 5,000워드/초, 쓰기 약 8,500워드/초입니다.

Linux와 macOS의 잠금 상태는 절대 경로인 `XDG_STATE_HOME/juart`에 저장하며, `XDG_STATE_HOME`이 없거나 비어 있거나 상대 경로이면 `~/.local/state/juart`를 사용합니다. Windows는 절대 경로인 `LOCALAPPDATA`의 `juart` 하위 디렉터리를 사용합니다. 기본 경로가 유효하지 않으면 작업 디렉터리에 따라 잠금을 나누지 않고 접근을 거부합니다.

**업그레이드 전에 이전 버전의 모든 `juart` 세션과 워커를 종료하세요.** 이전 클라이언트와 다른 JTAG 프로그램은 공통 잠금에 참여하지 않으며 자동으로 탐지·종료되지 않습니다. 메모리 작업 중에는 계속 종료된 상태여야 합니다.

임시 공간의 상위 경로도 보호되어야 합니다. 다른 사용자가 교체할 수 있는 비 sticky 공유 임시 경로는 네이티브 실행 전에 거부합니다. Linux `/tmp`처럼 root 또는 현재 사용자 소유의 sticky 디렉터리와 macOS의 사용자별 비공개 `TMPDIR`는 허용하며, Windows 임시 루트는 비공개여야 합니다. OS 임시 디렉터리를 이에 맞게 설정하세요.

쓰기 명령은 비동기 UART 연결 해제 전 사전 검사에서 비공개 `.mif`/`.hex` 복사본을 만듭니다. 이후 원본을 수정·교체해도 확보한 입력은 바뀌지 않습니다. 네이티브 도구 해제가 불확실하면 복사본을 유지하고 정리가 확인된 뒤 삭제합니다. 프로세스를 강제 종료하면 비공개 임시 파일이 남을 수 있지만 자동으로 재실행하지는 않습니다. 이는 신뢰한 스크립트나 같은 사용자 권한의 악성 코드를 제한하는 샌드박스가 아닙니다.

Linux 메모리 작업에는 **커널 5.3 이상**과 사용 가능한 `pidfd_open` / `pidfd_send_signal`이 필요합니다. 미지원 커널이나 시스템 호출이 차단된 환경은 도구 실행 전에 거부합니다. 같은 OS 계정·상태 디렉터리에서는 프로세스 간 공통 잠금으로 한 `juart`만 하드웨어를 소유합니다. UART 연결은 워커 종료·회수까지 잠금을 유지하므로 다른 CLI의 메모리 작업은 연결 해제 후에 실행해야 합니다.

번들 메모리 전용 스크립트 또는 검토한 사용자 메모리 전용 스크립트를 사용할 때 이 명령은 FPGA 프로그래밍이나 플래시 쓰기를 요청하지 않고 **이미 로드된 디자인의 메모리**에 접근합니다. 외부 Tcl은 **샌드박스로 제한되지 않으며** 사용자 권한으로 하드웨어 프로그래밍·플래시 쓰기나 다른 도구 실행을 할 수 있습니다. 대상 검사는 임의 Tcl 동작까지 제한하지 않으므로, 사용 전에 스크립트를 검토하고 신뢰할 수 있는지 확인하세요. 이 명령은 **세션에서 선택한 케이블**을 사용합니다. 선택한 케이블이 없으면 연결된 케이블이 정확히 하나여야 합니다. 디바이스는 **그 케이블의 체인에서 유일한 디바이스**여야 하며, 메모리 인스턴스 이름도 **정확히 일치하는 항목이 하나뿐**이어야 합니다. 선택한 케이블을 찾을 수 없는 경우, 선택 없이 케이블이 여러 개인 경우, 디바이스가 여러 개인 경우, 중복되거나 없는 인스턴스는 거부합니다. `--device`를 지정해도 다중 디바이스 체인이 허용되지는 않습니다. UART 인스턴스 번호가 아닌 메모리 인스턴스 이름을 사용하고 와일드카드는 사용하지 마세요.

1. §1.3의 환경 구성을 완료하세요. 실제 인스턴스 이름을 확인하고(아래 `RAM_A`는 예시), 기존 입력 파일과 출력 디렉터리를 준비하세요. 확장자는 소문자 `.mif` 또는 `.hex`여야 합니다(`.MIF` / `.HEX` 불가).
2. UART 전송이 끝날 때까지 기다리세요. 전송 중에는 메모리 명령이 대기열에 들어가지 않고 거부됩니다.
3. 현재 메모리를 **새 파일명**으로 덤프하세요.
   ```text
   :memget RAM_A "memory dumps/before.mif"
   ```
4. **이미 존재하는** 입력 파일의 내용을 기록하세요.
   ```text
   :memeset RAM_A "memory images/update.mif"
   ```
5. 다른 **새 파일명**으로 다시 읽은 뒤 적절한 외부 도구로 파일을 확인·비교하세요.
   ```text
   :mget RAM_A "memory dumps/after.mif"
   ```
   `:mset`은 `:memeset`의 별칭이고 `:mget`은 `:memget`의 별칭입니다. 기존 출력 파일명은 거부되므로 새 이름을 선택하세요.

각 작업에서 UART가 연결되어 있으면 `juart`가 자동으로 연결을 해제합니다. **작업 전에 연결되어 있었고 자식 프로세스의 종료·회수가 확인된 경우에만** 연결을 복원하며, 메모리 작업이 실패한 경우에도 이 규칙이 적용됩니다. 처음부터 연결 해제 상태였다면 그대로 유지됩니다. 프로세스 정리를 확인할 수 없으면 자동 재연결하지 않습니다. 재연결 실패는 메모리 작업 결과와 **별도로** 보고합니다. `:s`로 상태를 확인하고 원인을 해결한 뒤 `:c`로 복구하세요. 전송 모드, 대기 버퍼, 커서는 보존되며 **UART 데이터를 자동으로 전송하지 않습니다**.

Windows/Linux에서는 CLI를 강제 종료하면 OS 보호 기능이 메모리 도구를 종료합니다(Windows는 Job 프로세스 트리, Linux는 직접 실행한 네이티브 도구). 중단된 작업 기록이 있으면 같은 OS 계정에서 새 `juart`의 장치 검색과 연결을 차단합니다. `:d`로 프로세스 해제가 확인된 기록을 정리한 뒤 `:c`로 재연결하세요. 해제를 확인할 수 없으면 계속 차단하며, 소유권 파일을 삭제해서 우회하지 마세요. 기록 정리는 메모리 내용의 무결성을 보장하지 않으며 작업을 재실행하지 않습니다. 별도의 벤더 프로그램이나 다른 사용자 계정까지 제어하는 기능은 아닙니다. macOS에서는 메모리 작업 중 점유를 메모리 도구의 자식 프로세스가 보유한 juart 공통 하드웨어 잠금이 맡고, 도구를 시작하기 전에 작업 기록을 남깁니다. CLI 프로세스가 끝나면 표준 입력 파이프가 닫히는 즉시 메모리 도구도 종료되어 공유 리스가 해제됩니다. 이후에는 남은 작업 기록이 새 `juart`의 장치 검색과 연결을 차단하며, `:d`가 중단된 작업의 하드웨어 결과를 알 수 없다고 알린 뒤에 풀립니다. 그다음 `:c`로 재연결하고, 메모리를 다시 읽어 내용을 확인한 후 사용하세요. 다른 `juart` 프로세스가 아직 하드웨어를 점유하고 있으면 `:d`는 그 프로세스의 기록을 그대로 두고 그 사실을 알립니다.

도구 출력은 터미널 제어 문자를 안전하게 표시하며 실시간으로 출력합니다. **stdout/stderr 합계 1 MiB 제한**과 **120초 타임아웃**이 적용되며 한도 초과나 타임아웃은 작업 실패 및 프로세스 정리로 이어집니다. 작업 중 `Ctrl+C`는 프로그램을 종료하지 않고 메모리 작업을 취소합니다. 그동안 다른 키 입력과 붙여넣기는 버리고 나중에 재생하지 않습니다. 쓰기 실패·취소 시 메모리가 일부 변경됐을 수 있으므로 다시 읽어 확인한 후 재시도하세요. 쓰기는 자동 재시도하지 않습니다. macOS에서는 타임아웃이나 취소 시 메모리 도구의 자식 프로세스를 중지하고, 위 규칙에 따라 UART 대상을 복원합니다. 네이티브 덤프 도구에는 요청한 공유 출력 디렉터리의 임시 경로 대신 비공개 임시 공간을 전달합니다. 도구 해제 확인 후 대상 파일시스템의 열린 임시 파일 디스크립터로 복사하고 기존 파일을 교체하지 않고 게시합니다. 디렉터리 쓰기 권한이 있는 다른 사용자가 게시 후 파일 항목을 바꾸는 것까지 막지는 않습니다. 덤프 저장에는 NTFS·ext4처럼 하드 링크를 지원하는 파일시스템이 필요하며, 미지원 파일시스템에서는 대상을 덮어쓰지 않고 실패합니다. 범용 `:!` 셸 전환도 기존의 연결 해제 상태 전용 규칙에 따라 계속 사용할 수 있습니다.

**메모리 파일 처리**: macOS에서는 `juart`가 Quartus와 같은 레이아웃으로 덤프를 쓰고, 입력 파일도 직접 해석해 Quartus의 동작에 맞춥니다.

- MIF `ADDRESS_RADIX` / `DATA_RADIX`의 기본값은 `HEX`입니다. `DEC`는 부호 있는 값으로 해석합니다.
- MIF `WIDTH`와 `DEPTH`는 필수이며 `WIDTH`는 인스턴스와 일치해야 합니다. 파일의 `DEPTH`가 작으면 나머지 워드는 0이 되고, 크면 앞쪽 워드만 사용합니다.
- 언급되지 않은 주소는 0이며, 같은 주소에 대한 대입은 나중 것이 우선합니다. `[a..b] : v0 v1;`은 값 목록을 범위 안에서 반복합니다.
- Intel HEX는 각 워드의 하위 `WIDTH`비트를 사용하고 깊이를 넘는 워드는 무시합니다. 폭이 8의 배수이면 한 레코드에 여러 워드를 담을 수 있습니다.
- 폭이 8의 배수가 아니면 macOS는 워드가 둘 이상 담긴 HEX 데이터 레코드를 받지 않습니다. Quartus가 이런 레코드를 일관되게 해석하지 않기 때문입니다.
- macOS가 해석하는 입력 파일은 64 MiB 이하이고, 인스턴스는 16,777,216워드·4,096비트 이하입니다. 대입마다 쓰는 워드 수를 모두 세며 겹치는 대입도 포함합니다. 대입이 쓰는 워드가 모두 합쳐 67,108,864개를 넘는 파일은 나중 대입이 앞의 값을 반복하더라도 받지 않습니다. 주소 수보다 값이 많은 MIF 범위도 받지 않습니다.
- 전체 덤프가 64 MiB를 넘을 수 있는 인스턴스에 대해서는 macOS가 데이터 전송 전에 모든 메모리 명령을 거부합니다. 예를 들어 32비트 워드 1,398,098개, 1비트 워드 3,947,573개를 넘는 경우입니다. 사용자 스크립트가 쓴 것을 포함해 64 MiB를 넘는 덤프는 게시하지 않습니다.

---

## 6. 장애 복구 및 트러블슈팅 매트릭스

### 6.1 전송 / 전달 오류 처리

| 결과 유형 | `juart` 동작 | 운영자 조치 |
| --- | --- | --- |
| **0바이트 수락 확정 실패** (`accepted=0`, `uncertain=False`) | 텍스트 버퍼를 유지함(`:hex`는 재시도 가능한 명령 출력). | 연결·장치 상태를 복구(`:r`)한 뒤 명시적으로 `Enter` 또는 `:hex`를 재실행. |
| **부분 수락 또는 전송 불확실** (`accepted > 0` 또는 `uncertain=True`) | 활성 편집기를 비우고 `send_result`를 기록한 뒤 `accepted/requested`와 복구용 `Snapshot: ...` 표시. | 명령 중복 실행을 방지하기 위해 **자동 재전송이 비활성화**되어 있음. 장치 상태를 확인한 뒤 수동으로 재입력. |
| **쓰기 정체 / 타임아웃** | 해당 드라이버의 워커를 종료·회수하고 `ERROR`를 거쳐 `DISCONNECTED`로 전환. 확인된 수락 바이트 수 보고. | 케이블과 보드 응답을 확인하고 `:s` / `:i` 점검 후 `:c`로 재연결. |

### 6.2 연결, 드라이버 및 탐색 오류 진단표

| 증상 / 오류 코드 | 주요 원인 | 복구 절차 |
| --- | --- | --- |
| `architecture` — 런타임/라이브러리 불일치 | Quartus는 Windows/Linux x64가 필요함. macOS는 Python과 Homebrew dylib의 64-bit 아키텍처가 일치해야 함. | Quartus는 일치하는 네이티브 x64 Python 사용. macOS는 arm64 또는 x86_64 Python과 같은 아키텍처의 Homebrew 라이브러리 설치. |
| Quartus `installation` / `library` — `bin64` 또는 `linux64` 파일 누락 | `QUARTUS_ROOTDIR` / `--quartus-root` 미설정 또는 경로 오류. | `bin64/`(Windows) 또는 `linux64/`(Linux)를 포함한 경로를 지정하고 `--list-drivers`로 확인. |
| Quartus `server` (오류 `-1`) / `discovery` 실패 | JTAG 서버 미실행, OS 드라이버 누락 또는 권한 부족. | 동일 Quartus의 `jtagconfig --debug` 실행; `jtagd`, Windows USB-Blaster 드라이버 또는 Linux udev 권한 점검. |
| Quartus `target` (`-2`, `-7`, `-8`, 불완전 스캔 또는 계층형 노드) | 다중 케이블/UART, 불완전한 `jtagconfig --nodes` 스캔 또는 인덱스 오류. | `juart --list-cables`와 `jtagconfig --debug`를 확인해 `--cable`, `--device`, `--instance`를 명시 지정. |
| `driver` (`-3`, `-4`) / `connection` (`-5`) | 케이블 분리, 보드 전원 꺼짐 또는 USB 연결 끊김. | 보드 전원과 USB 케이블을 확인하고 `--list-cables` 확인 후 `:c`. |
| `contention` (오류 `-6`) | 다른 프로그램(`nios2-terminal`, Quartus Programmer, 다른 `juart` 등)이 UART 점유 중(보고 시 소유자 이름 표시). | 충돌 도구를 종료하거나 연결 해제한 뒤 `:c`. |
| Quartus `library` (오류 `-9`) | FPGA UART IP와 Quartus 라이브러리 버전 비호환. | FPGA JTAG UART IP와 호환되는 Quartus 설치 경로 지정. |
| `release` — 워커 해제 확인 불가 | 해당 드라이버의 자식 프로세스 종료·회수가 확인되지 않음. | 외부 프로그래머를 실행하기 전에 상태가 `DISCONNECTED`로 확정될 때까지 `:d` 재시도. |

macOS 추가 진단:

| 증상 | 점검 및 복구 |
| --- | --- |
| 라이브러리 누락·로드 실패·종속성 또는 아키텍처 오류 | §2.1의 두 절대 경로와 Python/Homebrew 아키텍처를 확인하고 `brew install libftdi libusb`로 설치하세요. 파일 검사 성공만으로 OS 로더의 종속성 검사가 통과한 것은 아닙니다. |
| USB 권한·드라이버 충돌·소유권 오류 | 직접 USB 접근 권한을 확인하고 케이블을 점유한 OS 드라이버나 다른 도구를 해제하세요. 다른 `juart` 또는 원본 엔진 소비자의 점유는 먼저 종료하세요. 잠금 파일 삭제로 우회하지 마세요. |
| 분리·오래된 케이블 ID | 연결을 복구한 뒤 `--list-cables`의 현재 식별자로 다시 시작하세요. 검증 구성에서는 USB 분리 시 보드 전원도 상실하므로 재연결만으로 SRAM 디자인이 남아 있다고 가정하지 말고 신원을 재확인해 정상 이미지를 복원하세요. 순서나 serial에 의존해 자동 대체하지 않으며 불확실한 데이터를 재전송하지 않습니다. |
| 대상 모호성·불완전 스캔·중첩 계층·중복 런타임 ID | 지원되는 단일 대상을 확인하세요. `--device`를 명시하면 해당 디바이스만 스캔하며, 그 디바이스의 안전 검증은 생략하지 않습니다. 중첩 계층은 지원하지 않습니다. |
| `--quartus-root` 거부 | `macos` 드라이버는 Quartus를 사용하지 않습니다. 옵션을 빼고 실행하세요. 환경의 `QUARTUS_ROOTDIR`는 무시합니다. |
| 메모리 사전 검사에서 `this Python has no Tcl (tkinter) for memory scripts; …` | `juart`를 실행하는 Python에 Tcl(tkinter)이 없습니다. UART 연결은 유지됩니다. uv가 관리하는 Python(Tcl 포함, 예: 소스 체크아웃에서 `uv run juart`)으로 `juart`를 실행하거나, tkinter가 포함된 Python(대응하는 `python-tk` formula를 설치한 Homebrew Python 등)을 사용한 뒤 `python -c "import tkinter; tkinter.Tcl()"`로 확인하세요. |
| 버전 0 메모리 노드 거부 | 디자인에 버전 0 SLD 메모리 노드가 있습니다(지원 버전은 1과 2). 최신 Quartus(버전 2 생성)로 디자인을 다시 빌드하세요. |

### 6.3 로깅 오류

- **파일 이미 존재 / 잘못된 경로**: `:log start`는 UART 세션을 방해하지 않고 실패합니다. 새 파일명을 지정하세요(공백 포함 시 따옴표 사용).
- **큐 오버플로(미확인 레코드 256건 초과) 또는 디스크 쓰기 실패**: `last_written`을 포함한 오류를 표시하고 로깅만 중지하며 UART 연결은 유지됩니다. 디스크 공간·권한을 점검하고 필요하면 새 파일명으로 로깅을 다시 시작하세요.

---

## 7. 검증 및 실장비 하드웨어 수락 테스트 런북

### 7.1 하드웨어 비의존 테스트 스위트

명령 파싱, 테스트 전용 페이크를 이용한 세션 수명 주기, 네이티브 ABI 픽스처, 워커 타임아웃·회수, 로깅, 터미널 입력, CLI 패키징, 셸 연동을 보드 없이 검증합니다(테스트 페이크는 `tests/`에 국한).

```bash
# uv 사용 시
uv run pytest
uv run ruff check .

# pip 사용 시 (개발 도구가 설치된 .venv 활성화 후)
pytest
ruff check .
```

선택적으로 `JUART_MEMORY_GOLDENS=<dir>`을 설정하면 `tests/test_memfile.py`가 Quartus가 만든 원본 덤프 파일과 비교합니다. 설정하지 않으면 그 파일 비교만 건너뛰며, 내장된 Quartus 덤프 해시 검사는 항상 실행됩니다.

### 7.2 선택적 실장비 FPGA 에코 수락 테스트

아래는 기존 Windows/Linux Quartus 경로입니다. macOS 통합 백엔드의 별도 실장비 확인과 한계는 §7.4를 참고하세요. macOS 캠페인은 별도 승인·보드 신원 확인·복구 가능한 해시 기록 SRAM 이미지가 필요하며, 플래시 쓰기와 `Ctrl+D`·HEX·무작위 바이너리를 포함한 모든 경로의 `0x04` 전송을 금지합니다. 일반 제품의 `Ctrl+D` → `0x04` 동작과 위 경고는 그대로 유지됩니다. 부분 전송·취소·워커 종료·분리 후 FPGA FIFO가 남을 수 있으므로 이후 영향받은 노드의 정확 에코·재전송 방지 비교 전에 기록된 정상 SRAM 상태를 복원해야 합니다. 과거 원본 엔진 결과는 출처 기록이지 이 통합의 인증이 아닙니다. 주입한 USB 오류도 실제 분리·재연결 증거와 구별합니다.

> **사전 조건**: 연결된 FPGA에 수신 바이트를 그대로 되돌려주는 JTAG UART 바이트 에코(루프백) 디자인이 **이미 로드**되어 있어야 합니다. 이 테스트는 보드를 프로그래밍·리셋·플래시하지 않으며, `0x04`(EOT)를 정지 바이트로 처리하는 디자인에서도 멈추지 않도록 `0x04`를 전송하지 않습니다. `JUART_RUN_HARDWARE=1`이 없으면 자동으로 건너뜁니다.

```powershell
# PowerShell — 실제 Quartus 경로와 --list-cables 케이블 이름 입력
$env:JUART_RUN_HARDWARE = "1"
$env:JUART_HARDWARE_ROOT = "C:/altera/25.1std/qprogrammer"
$env:JUART_HARDWARE_CABLE = "USB-Blaster [USB-0]"
# 선택적 재정의 (기본값: device=1, instance=0)
# $env:JUART_HARDWARE_DEVICE = "1"
# $env:JUART_HARDWARE_INSTANCE = "0"

uv run pytest -q tests/test_hardware.py
# pip 환경(uv 없이) 실행 시:
# .venv\Scripts\python.exe -m pytest -q tests/test_hardware.py

# 테스트 후 opt-in 환경 변수 제거
Remove-Item Env:JUART_RUN_HARDWARE
```

테스트 통과 후 동일한 설치 경로로 대화형 세션을 실행할 수 있습니다.

```powershell
uv run juart --quartus-root C:/altera/25.1std/qprogrammer
```

### 7.3 검증된 레퍼런스 기준선

다음은 기존 Quartus 경로의 과거 기준선이며 새 macOS 통합의 실장비 인증이 아닙니다. Cyclone V **`5CEBA4F23C7`**, **USB-Blaster**, **Quartus Programmer 25.1** 환경에서 다음 항목을 검증했습니다.

- [x] `direct` 모드 문자 에코 및 명시적 `Enter`(`0x0D`) 에코
- [x] `0`, `3`, `63`, `64`, `65`, `256`, `4096`바이트 정확 버퍼 전송(빈 버퍼 시 무전송, 후행 제어 바이트 없음)
- [x] 원시 바이너리 `:hex` 에코(`00 01 08 09 0a 0d 1b 3a 7f 80 fe ff`) 및 JSONL `tx`/`rx` 일치
- [x] `:d` 리소스 해제, 독립 외부 UART 점유, 대기 입력이 보존된 `:connect` 재연결
- [x] 외부 프로그래머를 통한 휘발성 SRAM 재프로그래밍 전후 대기 입력 보존(자동 재전송 없음)
- [x] Mintty 내 네이티브 Windows Python 환경에서의 실장비 에코 통신

### 7.4 macOS 통합 백엔드의 실장비 확인 범위

**DE0-CV(Cyclone V 5CEBA4F23C7)·USB-Blaster I(serial `91d28408`)·macOS arm64**에서 설치된 자체 백엔드를 확인했습니다. 임의의 보드·케이블·JTAG/Atlantic 토폴로지 또는 중첩 계층 지원을 뜻하지 않습니다.

- 정상 `echo` / `echo_memory` SRAM 이미지에서 65,536바이트 정확 에코가 PASS였습니다. 흐름 제어 픽스처에서는 1 MiB 정확 에코를 **실측 600.5초**에 완료했습니다. 이번 측정값이지 속도 보장은 아닙니다. 스트레스 관측은 호스트 링·크레딧과 실제 엔진 반환값이며 FPGA 내부 텔레메트리가 아닙니다.
- 연결·해제를 **105회**(스모크 5회, 단일 노드 50회, 형제 UART를 해제 후 순차 선택하는 50회) 확인했습니다. 수신을 배출하지 않을 때의 타임아웃, 취소, 워커 강제 종료와 회수·해제도 확인했으며 영향받은 노드의 다음 정확 비교 전에는 정상 SRAM 상태를 복원했습니다.
- 운영자가 실제 케이블을 분리해 열거 목록에서 사라지는 것을 관측했습니다. 분리는 **프로브 사이**에 발생했으며 이 구성에서는 USB 케이블이 보드에도 전원을 공급하므로 **USB 연결 끊김과 보드 전원 상실의 복합 사건**이었습니다. 보드 전원을 유지한 USB 단독 장애나 네이티브 write 실행 중 분리를 입증한 것은 아닙니다.
- 재연결 후 재열거와 IDCODE **`02b050dd`** 재확인을 거쳐 해시가 기록된 `echo_memory`를 휘발성 SRAM에 복원했습니다. 새 태그를 사용한 **65,536바이트 정확 에코는 PASS**였습니다. 복원 후 비교 결과이며 장애 전 불명확한 수락 바이트 수를 확정하는 것은 아닙니다.

증거는 `dist/physical-unplug-result.json`, `dist/physical-programming.jsonl`, `dist/physical-echo.jsonl`, `dist/physical-stress-attempt2.json`, `dist/physical-cycles-summary.json`, `dist/physical-faults.jsonl`에 기록되어 있습니다. 과거 원본 엔진 결과는 출처 기록으로만 남습니다. **이 제한된 UART 구현 범위의 최종 아키텍처·QA·수락 리뷰는 통과했습니다.** 릴리즈 완료·특정 버전 수록을 주장하지 않습니다.

### 7.5 선택적 macOS 메모리 왕복 테스트

> **사전 조건**: macOS에서 Tcl이 포함된 Python(§1.3)을 사용하고, JTAG UART와 런타임에 수정 가능한 메모리 인스턴스가 있는 디자인(예: `echo_memory`)이 FPGA에 **이미 로드**되어 있어야 합니다. FPGA를 프로그래밍하지 않으며 마지막에 원래 메모리 내용을 복원합니다. `JUART_RUN_MACOS_MEMORY=1`이 없으면 건너뜁니다.

```bash
JUART_RUN_MACOS_MEMORY=1 JUART_MACOS_MEMORY_INSTANCE=<name> uv run pytest -q tests/test_macos_memory_hardware.py
```

실제 UART를 쓰는 Session을 통해 memget으로 `.mif`와 `.hex`를 읽고, 모든 워드를 반전한 내용을 써서 다시 읽어 비교한 뒤, 원래 내용을 복원해 확인합니다.

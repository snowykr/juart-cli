[English](user-guide.en.md) | [日本語](user-guide.ja.md) | [한국어](user-guide.ko.md) · [README](../README.ko.md)

# juart 사용자 가이드

이 가이드는 `juart` 설치, 보드 연결, 일상적인 사용법, 메모리 읽기와 쓰기, 문제 해결, 테스트 스위트를 다룹니다.

---

## 1. 설치와 준비

### 1.1 필요한 것

| 항목 | Windows | Linux | macOS |
| --- | --- | --- | --- |
| Python | 3.12 이상, x64 | 3.12 이상, x64 | 3.12 이상, arm64 또는 x86_64 |
| 드라이버 | `quartus` | `quartus` | `macos`(내장) |
| 설치할 소프트웨어 | Quartus 또는 단독 설치형 Quartus Programmer | Quartus 또는 단독 설치형 Quartus Programmer | Python과 같은 아키텍처의 Homebrew `libftdi`와 `libusb` |
| `juart`가 쓰는 파일 | `bin64\jtag_client.dll`, `bin64\jtag_atlantic.dll`, `bin64\jtagconfig.exe` | `linux64/libjtag_client.so`, `linux64/libjtag_atlantic.so`, `linux64/jtagconfig` | §2.1에 나오는 라이브러리 두 개 |
| 케이블 접근 | 케이블의 OS 드라이버와 Quartus JTAG 서버 | Quartus JTAG 서버(`jtagd`)와 케이블 사용 권한 | USB 직접 접근. 다른 프로그램이 케이블을 쓰고 있지 않아야 합니다 |
| 메모리 명령에 추가로 필요한 것 | `bin64\quartus_stp.exe` | `linux64/quartus_stp`와 Linux 커널 5.3 이상 | Tcl이 포함된 Python(§1.3) |

FPGA에는 JTAG UART가 들어 있는 디자인이 미리 올라가 있어야 합니다. `juart`는 FPGA를 프로그래밍하지 않고 플래시에도 쓰지 않습니다. 번들 디자인을 빌드하고 올리는 방법은 §1.4에 있습니다.

Quartus 도구, 벤더 라이브러리, 케이블 드라이버, Homebrew 라이브러리는 따로 설치합니다. Python 패키지에는 벤더 라이브러리도 FPGA 비트스트림도 들어 있지 않습니다. `:!`로 실행하는 명령과 `--hdl-dir`로 지정하는 Tcl 스크립트는 사용자 본인의 권한으로 실행됩니다.

### 1.2 juart 설치

```bash
uv tool install juart-cli
juart --version
```

pip를 쓴다면 가상 환경 안에서 `python -m pip install juart-cli`를 실행합니다. `juart`와 `python -m juart`는 같은 프로그램을 실행합니다.

macOS에서는 라이브러리 두 개를 먼저 설치합니다. `macos` 드라이버는 0.3.0 이상 버전에 들어 있습니다.

```bash
brew install libftdi libusb
uv tool install "juart-cli>=0.3.0"
```

개발 중인 버전을 쓰려면 어느 플랫폼에서든 `uv tool install git+https://github.com/snowykr/juart-cli`로 저장소에서 설치합니다. Homebrew가 아닌 곳에 있는 `libftdi`와 `libusb`를 쓰는 방법은 §2.1에 있습니다.

소스 체크아웃에서 실행하는 방법은 §8.1에 있습니다.

### 1.3 메모리 명령 준비

`:mset`과 `:mget`은 `memset.tcl`과 `memget.tcl`이라는 Tcl 스크립트 두 개를 실행합니다. 둘 다 패키지에 들어 있으며, `--hdl-dir`로 다른 디렉터리를 지정하지 않으면 `juart`는 번들 스크립트를 씁니다.

**Windows와 Linux**에서는 `juart`가 쓰는 Quartus(§2.1)의 `quartus_stp`가 스크립트를 실행합니다.

**macOS**에서는 `juart` 안에서 스크립트를 실행하며, Python이 tkinter를 통해 제공하는 Tcl 인터프리터를 씁니다. uv가 관리하는 Python에는 Tcl이 들어 있습니다. Homebrew Python은 그 Python에 맞는 `python-tk` formula를 설치하면 쓸 수 있습니다. 아래 명령은 `PATH`에 있는 `python3`를 확인합니다. `juart`는 세션에서 첫 메모리 명령을 시작할 때 자신을 실행하는 Python을 확인합니다.

```bash
python3 -c "import tkinter; tkinter.Tcl()"
```

Tcl이 없는 Python에서는 UART를 해제하기 전에 메모리 명령이 멈추고, `Memory preflight failed: Cannot prepare memory operation: this Python has no Tcl (tkinter) for memory scripts; run juart with a Python that includes tkinter, such as a uv-managed Python` 메시지가 나옵니다. `uv tool install --managed-python`으로 설치하면 uv가 관리하는 Python이 선택됩니다.

직접 만든 스크립트를 쓰려면 그 디렉터리를 넘겨줍니다. 네이티브 Windows Python에는 Windows 경로를 씁니다.

```powershell
juart --hdl-dir "C:/my scripts"
```

Cygwin에서는 `juart`를 실행하는 네이티브 Windows Python에 맞게 경로를 변환합니다.

```bash
juart --hdl-dir "$(cygpath -w /path/to/my-scripts)"
```

macOS와 Linux에서는 POSIX 경로를 씁니다.

```bash
juart --hdl-dir ~/my-scripts
```

macOS에서 스크립트가 호출할 수 있는 Quartus 인시스템 메모리 명령은 `get_hardware_names`, `get_device_names`, `get_editable_mem_instances`, `begin_memory_edit`, `end_memory_edit`, `read_content_from_memory`, `write_content_to_memory`, `save_content_from_memory_to_file`, `update_content_to_memory_from_file`입니다. 각 명령의 `-timeout` 옵션도 쓸 수 있습니다. `qexit -success`와 `qexit -error`도 쓸 수 있으며, 종료 상태는 `quartus_stp`와 같은 0과 3입니다. `package require ::quartus::insystem_memory_edit`는 성공하고, `post_message`는 메시지를 출력합니다. 그 밖의 Quartus Tcl 패키지와 명령, `quartus(version)` 같은 변수는 macOS에 없습니다. 스크립트는 Python에 포함된 Tcl(Tcl 8.6 또는 9.0)로 실행되고, 케이블 이름은 `--list-cables`가 출력하는 형식입니다.

macOS의 `begin_memory_edit`은 해당 디바이스의 가장 최근 `get_editable_mem_instances` 결과와 다른 인스턴스 목록을 거부합니다. 데이터를 다루는 각 명령은 전송 직전에 대상 메모리 노드의 정보를 다시 읽고, 인스턴스가 바뀌었으면 중단합니다. 메모리 명령이 실행되는 동안에는 FPGA 구성을 바꾸지 마세요.

어느 플랫폼에서든 `juart`는 가드를 거쳐 스크립트를 실행합니다. 가드는 먼저 케이블, 디바이스, 메모리 인스턴스를 확인합니다(§5.4). 스크립트 안에서 `get_hardware_names`, `get_device_names`, `get_editable_mem_instances`는 확인된 케이블, 디바이스, 인스턴스만 돌려줍니다. `-hardware_name`과 `-device_name`은 어느 쪽을 먼저 적어도 됩니다. 가드가 명령을 거부하면 `juart memory guard:`로 시작하는 한 줄이 출력됩니다. 스크립트에서 오류가 나면 `juart memory script error:` 뒤에 파일 이름과 줄 번호가 들어 있는 Tcl 스택이 출력됩니다.

스크립트는 믿고 실행하는 코드입니다. 사용자 본인의 권한으로 실행되며 다른 도구를 실행할 수도 있습니다. 내용을 확인한 스크립트만 쓰세요.

### 1.4 번들 FPGA 예제

`juart --copy-examples DIRECTORY`는 번들 스크립트와 FPGA 소스를 새 디렉터리에 복사하고 종료합니다. Quartus도 보드도 필요 없으며, 이미 있는 디렉터리는 거부합니다.

```bash
juart --copy-examples juart-examples
cd juart-examples/fpga
quartus_sh -t build.tcl echo
# 메모리 인스턴스가 있는 에코 디자인을 빌드하려면:
quartus_sh -t build.tcl echo_memory
```

| 디자인 | 내용 |
| --- | --- |
| `echo` | 받은 바이트를 모두 그대로 돌려주는 JTAG UART. `HEX1`과 `HEX0`에 마지막으로 받은 바이트가 표시됩니다. |
| `echo_memory` | 같은 에코에, `:mset`과 `:mget`에 쓰는 256워드, 32비트 메모리 인스턴스 `DMEM`을 더한 것. `HEX1`과 `HEX0`에는 `SW[7:0]`이 가리키는 주소의 `DMEM` 워드 하위 바이트가 표시됩니다. |

두 디자인 모두 DE0-CV 보드(Cyclone V 5CEBA4F23C7)용이며, 디바이스와 핀 할당은 `build.tcl`이 설정합니다. 다른 보드에서 쓰려면 그 보드에 맞는 디바이스와 핀 설정이 필요합니다. 빌드하려면 Cyclone V 디바이스를 지원하는 Quartus가 필요하고, `quartus_sh`가 `PATH`에 있어야 합니다. 프로젝트는 `fpga/build/<design>/`에, 비트스트림은 `fpga/build/<design>/output_files/<design>.sof`에 생깁니다.

비트스트림은 Windows나 Linux의 Quartus Programmer로, `fpga` 디렉터리에서 올립니다.

```bash
quartus_pgm -c "USB-Blaster [USB-0]" -m JTAG -o "p;build/echo/output_files/echo.sof"
```

`-c`에는 `jtagconfig`가 출력하는 케이블 이름을 적습니다. `juart`는 FPGA를 프로그래밍하지 않습니다. 올린 디자인은 보드 전원이 꺼질 때까지 유지됩니다.

두 디자인이 바이트 `0x04`를 받았을 때의 동작은 §4.4에서 설명합니다. 예제 소스에 적용되는 고지는 §9에 정리했습니다.

---

## 2. 대상 찾기와 연결

### 2.1 드라이버 확인과 케이블 목록

기본값인 `--driver auto`는 macOS에서 `macos`를, Windows와 Linux에서 `quartus`를 고릅니다. 해당 플랫폼에서 쓸 수 없는 드라이버를 지정하면 오류가 납니다.

`--list-drivers`는 드라이버마다 한 줄씩, 이름, `available` 또는 `unavailable`, 상세 내용을 탭으로 구분해 출력합니다. 파일이 있는지만 확인합니다. `--list-cables`는 선택된 드라이버로 연결된 케이블을 조회해 식별자를 한 줄에 하나씩 출력합니다.

```powershell
# PowerShell (Windows). 첫 줄은 Quartus 도구가 PATH에 없을 때만 필요합니다
$env:QUARTUS_ROOTDIR = 'C:\altera_lite\25.1std\quartus'
juart --list-drivers
juart --list-cables
```

```bash
# Bash (Linux). 첫 줄은 Quartus 도구가 PATH에 없을 때만 필요합니다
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

Windows와 Linux에서 `juart`는 다음 순서로 확인해서, 처음 해당하는 것을 Quartus 설치 디렉터리로 씁니다.

1. `--quartus-root`
2. `QUARTUS_ROOTDIR`
3. `PATH`에서 처음 찾은 `jtagconfig` 또는 `quartus_stp`가 들어 있는 설치 디렉터리

설치 디렉터리는 `bin64`(Windows) 또는 `linux64`(Linux)가 들어 있는 디렉터리입니다. 그 한 단계 위 디렉터리를 지정해도 됩니다. 그러면 `juart`는 그 안의 `quartus` 또는 `qprogrammer` 하위 디렉터리를 씁니다. 설치 디렉터리를 찾지 못하면 `Set --quartus-root or QUARTUS_ROOTDIR to the Quartus installation directory; no Quartus installation was found through jtagconfig or quartus_stp on PATH.`가 출력됩니다. macOS에서는 `--quartus-root`가 오류로 처리되고 `QUARTUS_ROOTDIR`은 무시됩니다.

macOS 드라이버는 라이브러리 두 개를 로드합니다. 기본 경로는 다음과 같습니다.

| Python 아키텍처 | libftdi1 | libusb |
| --- | --- | --- |
| arm64 | `/opt/homebrew/opt/libftdi/lib/libftdi1.dylib` | `/opt/homebrew/opt/libusb/lib/libusb-1.0.dylib` |
| x86_64 | `/usr/local/opt/libftdi/lib/libftdi1.dylib` | `/usr/local/opt/libusb/lib/libusb-1.0.dylib` |

다른 곳에 있는 라이브러리를 쓰려면 `JUART_LIBFTDI`와 `JUART_LIBUSB`에 두 라이브러리 파일의 절대 경로를 지정합니다. 변수 하나가 기본 경로 하나를 대신하며, 값이 비어 있는 변수는 설정하지 않은 것으로 봅니다.

준비가 끝난 macOS 환경에서는 다음과 같이 출력됩니다.

```text
quartus	unavailable	Quartus requires native Windows x64 or Linux x64 Python and matching libraries.
macos	available	libftdi/libusb files found; architecture, permissions and USB ownership are checked in the worker.
```

`available`은 파일이 있다는 뜻입니다. 라이브러리 로드와 USB 권한 확인은 연결하거나 케이블 목록을 조회할 때 드라이버가 수행합니다. `--list-cables`에는 `--connect-timeout`의 제한 시간이 적용됩니다(§2.4). 연결된 케이블이 하나도 없으면 `--list-cables`는 상태 1로 종료하고 `No JTAG cables detected.`를 출력합니다. Quartus `jtagconfig`가 직접 실패를 보고한 경우에는 `jtagconfig discovery failed: ...`를 출력합니다.

### 2.2 실행과 대상 지정

케이블, FPGA, JTAG UART가 각각 하나뿐이면 대상 옵션 없이 `juart`를 실행합니다.

```bash
juart
```

후보가 여러 개이면 `juart`는 찾은 것을 알려 줍니다. 예를 들어 `Several JTAG cables found: <cables>. Select one with --cable.`이나 `Several JTAG UARTs found: device 1 instance 0, device 1 instance 1. Select one with --device and --instance.`입니다. 이럴 때는 대상을 지정합니다.

```bash
juart --cable "USB-Blaster [USB-0]" --device 1 --instance 0
```

- `--cable`: 식별자. `--list-cables`가 출력한 그대로 적습니다.
- `--device`: JTAG 체인에서 FPGA의 위치. 1부터 셉니다. 기본값은 JTAG UART가 있는 유일한 디바이스입니다.
- `--instance`: JTAG UART 인스턴스 번호. 0~255. 기본값은 유일한 인스턴스입니다.

`--device 0`이나 `--instance 256`처럼 범위를 벗어난 값을 지정하거나 `--list-drivers`, `--list-cables`, `--copy-examples`, `--macro-file` 가운데 둘 이상을 함께 지정하면 사용법 오류가 됩니다. `juart`는 이유를 출력하고 상태 2로 종료합니다. 표준 입력이나 표준 출력이 터미널이 아닌 상태에서 대화형 세션을 시작해도 상태 2로 종료합니다. Windows와 Linux에서는 `jtagconfig`가 다른 케이블에 대해 실패를 보고해도, `--cable`로 지정한 케이블에 연결하는 데에는 영향이 없습니다.

macOS의 케이블 식별자는 `usbblaster:<pid>:<bus>:<address>:<serial>` 형식입니다. 차례로 16진수 네 자리로 적은 USB 제품 ID, 10진수로 적은 USB 버스 번호와 주소, 시리얼 번호의 UTF-8 바이트를 16진수로 적은 값입니다. 케이블이 시리얼 번호를 알려 주지 않으면 마지막 항목은 `-`입니다. 케이블을 뽑았다 꽂으면 버스 번호와 주소가 바뀔 수 있으니, 식별자는 `--list-cables`를 다시 실행해서 복사하세요. 현재 연결된 어느 케이블과도 일치하지 않는 식별자를 지정하면 `Cable <identifier> is not connected; run --list-cables and select a current ID.`가 출력됩니다.

```bash
juart --cable 'usbblaster:6001:1:2:-' --device 1 --instance 0
```

macOS에서는 TDO에 가장 가까운 디바이스가 디바이스 1입니다. `--instance`에는 JTAG UART가 실행 중에 보고하는 인스턴스 번호를 적습니다. `--device`를 지정하지 않으면 드라이버는 체인의 모든 디바이스를 스캔해서 JTAG UART를 찾습니다. `--device`를 지정하면 그 디바이스만 스캔합니다. 드라이버가 받아들이는 체인의 조건은 §7.1에 있습니다.

Windows와 Linux에서는 다음 Quartus 도구로 체인과 노드를 자세히 볼 수 있습니다.

```bash
jtagconfig --debug
```

### 2.3 시작 동작과 워커 프로세스

- **처음 나오는 줄**: `juart`는 `Type : to enter a command - :h shows help, :q quits.`를 출력한 뒤 `Load command macros with --macro-file PATH; :macro list shows them.`(`--macro-file`로 매크로를 1개 이상 불러왔으면 `Loaded N macro(s). Use :macro list, :macro show NAME or :macro run NAME [ARG ...].`)을 출력하고 연결합니다. 연결에 성공하면 선택된 대상이 `Connected: cable <cable>, device <device>, instance <instance>.`로 출력됩니다.
- **시작할 때 보드가 없는 경우**: `juart`는 `Connection failed: ...` 뒤에 원인을 출력하고 `disconnected` 상태로 열려 있습니다. 원인을 해결한 뒤 `:c`로 연결합니다.
- **워커 프로세스**: 각 드라이버는 네이티브 라이브러리를 별도의 워커 프로세스에서 로드합니다. 터미널 프로세스는 로드하지 않습니다. UART 워커는 별도의 세션(Windows에서는 별도의 프로세스 그룹)에서 실행됩니다. 그래서 `Ctrl+C`는 워커가 아니라 `juart`에 전달됩니다. macOS와 Linux에서는 터미널 창을 닫을 때도 마찬가지입니다. `juart`는 이를 받아 JTAG UART를 차례로 해제합니다. 메모리 도구와 `jtagconfig`는 터미널의 프로세스 그룹에서 실행됩니다. 그래서 이 시그널들은 `juart`와 함께 메모리 도구, `jtagconfig`, 그리고 메모리 스크립트가 시작한 프로세스에도 전달됩니다.
- **한 번에 한 세션**: OS 계정마다 `juart` 프로세스 하나가 케이블 탐색부터 워커 종료까지 하드웨어를 점유합니다. 두 번째 세션에는 하드웨어가 사용 중이라는 메시지가 나옵니다. 그 두 번째 세션에서도 `:d`와 `:q`는 평소처럼 쓸 수 있습니다.
- **중단된 메모리 명령**: `juart` 프로세스가 강제 종료된 메모리 명령은 하드웨어를 막는 기록을 남깁니다(§5.4). 다음 세션의 연결은 `An unreconciled memory journal blocks hardware access.`가 들어 있는 메시지와 함께 실패합니다. `:d`가 기록을 지우고 `Recovered an interrupted memory operation; its hardware result is unknown.`을 출력하며, `:c`로 연결합니다.
- **자동 재전송 없음**: 타임아웃, 전송 실패, 재연결 뒤에 `juart`가 알아서 다시 보내는 일은 없습니다. 이때 나오는 메시지는 §6.1에서 설명합니다.
- **종료 시그널**: `SIGTERM`, `SIGHUP`(터미널 창을 닫을 때), `SIGBREAK`(Windows의 `Ctrl+Break`)를 받으면 `juart`는 `:q`와 같은 절차로 종료합니다. JTAG UART를 해제하고, 로그를 멈추고, 터미널을 원래 상태로 되돌립니다. 종료 상태는 128에 시그널 번호를 더한 값으로, `SIGTERM`이면 143, `SIGHUP`이면 129입니다. `nohup`으로 실행했을 때의 `SIGHUP`처럼 `juart`를 시작할 때 무시하도록 설정되어 있던 시그널은 계속 무시됩니다.
- **강제 종료된 경우**: `juart` 프로세스가 강제 종료되면 macOS와 Linux의 UART 워커는 약 5초 안에 스스로 종료하고 케이블을 해제합니다. Windows의 워커는 입력이 닫히면 종료합니다.
- **macOS의 케이블 출력**: `:d`, `:q`, 종료 시그널, 메모리 명령 뒤에 macOS 드라이버가 케이블을 닫을 때, 마지막으로 보내는 명령으로 케이블의 JTAG 출력을 끕니다. 이 명령은 클록 에지를 만들지 않으므로 FPGA의 JTAG 상태는 바뀌지 않습니다.

### 2.4 타임아웃

| 옵션 | 제한하는 대상 | 범위(초) | 기본값 | 제한 시간에 도달하면 |
| --- | --- | --- | --- | --- |
| `--connect-timeout SECONDS` | 연결 한 번. 케이블 탐색, 드라이버 시작, JTAG UART 열기를 합친 시간입니다. `--list-cables`에도 적용됩니다. | 0.1~60 | 3 | `juart`는 `Connection failed: ...` 뒤에 타임아웃을 알리는 메시지를 출력하고 `disconnected` 상태로 열려 있습니다. |
| `--write-timeout SECONDS` | 전송할 때 JTAG UART가 데이터를 받아들이기를 기다리는 시간. `juart`는 드라이버 쓰기 한 번에 최대 256바이트를 보냅니다. `macos` 드라이버의 쓰기는 앞부분의 바이트를 하나 이상 받아들인 첫 USB 교환 뒤에 돌아옵니다. 받아들인 바이트가 있으면 `juart`는 남은 바이트를 새 쓰기로 보내고 제한 시간을 다시 잽니다. 받아들인 바이트가 0인 동안에는 수신만 있는 교환을 포함해 제한 시간이 계속 흐릅니다. `quartus` 드라이버의 쓰기는 JTAG UART가 쓰기의 일부나 전부를 받아들이고 이어지는 플러시가 끝난 뒤에 돌아옵니다(받아들인 바이트가 0이면 바로 돌아옵니다). | 0.1~60 | 2 | `juart`는 `Send stopped: ...` 줄(§6.1)과 `Transport failed: ...`를 출력하고, UART 연결이 끊깁니다. |
| `--memory-timeout SECONDS` | `:mset` 또는 `:mget` 한 번의 실행. | 0.1~3600 | 120 | 전송이 멈추고, Windows와 Linux에서는 `Memory command failed: Quartus memory operation timed out.`, macOS에서는 `Memory command failed: Memory tool operation timed out.`이 출력됩니다. |

범위는 두 드라이버에서 같습니다. 범위를 벗어난 값이나 숫자가 아닌 값을 지정하면 사용법 오류가 되고, 상태 2로 종료합니다.

---

## 3. 터미널과 셸

`:!`는 `--shell`로 지정한 셸을 씁니다. 지정하지 않으면 Windows에서는 `COMSPEC`, 그 밖에서는 `SHELL`을 씁니다. `cmd`, `powershell`, `pwsh`, `sh`, `bash`, `zsh`, `dash`, `ksh`, `fish`, `csh`, `tcsh`에는 각 셸의 명령 실행 옵션으로 명령을 넘깁니다. macOS와 Linux에서는 그 밖의 셸도 쓸 수 있습니다. `:!`만 입력하면 그 셸이 열리고, `:! <command>`는 `/bin/sh -c`로 명령을 실행합니다. Windows에서 쓸 수 있는 셸은 `cmd`, PowerShell, 위에 적은 POSIX 셸입니다.

`juart`는 `:status`와 `:help`에 표시할 수 있도록 시작할 때 셸을 확인하며, 셸이 없거나 쓸 수 없으면 `:!`를 쓸 때 보고합니다. 이때 `Shell unavailable: ...`가 출력되며, 다른 셸을 고르는 방법으로 `--shell`을 알려 줍니다.

### 3.1 네이티브 Windows(PowerShell, CMD, Git Bash)

네이티브 Windows x64 Python과 Windows용 Quartus(`bin64`)를 함께 씁니다.

```powershell
# :!에 PowerShell 사용
juart --shell powershell.exe

# :!에 Git Bash 사용
juart --shell "C:\Program Files\Git\bin\bash.exe"
```

### 3.2 Cygwin Bash와 Mintty

네이티브 Windows Python에 설치한 `juart`를 실행하고, Cygwin Bash를 Windows 경로로 넘겨줍니다.

```bash
juart --shell "$(cygpath -w /bin/bash)"
```

- Cygwin Python은 다른 플랫폼으로 취급됩니다. 네이티브 Windows Python을 쓰세요.
- `juart` 명령에 넘기는 파일 인수는 Windows 경로입니다. `/cygdrive/...` 경로는 먼저 `cygpath -w`로 변환합니다.
- Cygwin 로그인 셸은 자체 `PATH`를 설정합니다. 프로파일 없이 시작한 셸에서는 그 셸의 `PATH` 앞에 `/usr/bin:/bin`을 추가합니다.

### 3.3 macOS

```bash
juart --shell /bin/zsh
```

Python과 Homebrew의 아키텍처를 맞춥니다. arm64 Python에는 `/opt/homebrew`가, x86_64 Python에는 `/usr/local`이 맞습니다. 라이브러리가 없거나 아키텍처가 맞지 않으면, 맞는 Homebrew로 `libftdi`와 `libusb`를 다시 설치하거나 `JUART_LIBFTDI`와 `JUART_LIBUSB`로 아키텍처가 맞는 라이브러리를 지정하세요(§2.1).

드라이버는 Quartus나 JTAG 서버를 거치지 않고 USB로 케이블과 직접 통신합니다. 케이블은 한 번에 한 프로그램만 쓸 수 있으므로, 연결하기 전에 다른 JTAG 도구를 종료하세요.

드라이버는 터미널에 넘길 수신 바이트를 65536바이트까지 보관합니다. 전송이 대기 중일 때도 수신은 계속됩니다.

### 3.4 WSL

다음 두 구성 가운데 하나를 고릅니다.

1. **WSL에서 Windows 도구 사용**: 네이티브 Windows Python과 Windows용 Quartus(`bin64`)를 실행합니다.
2. **WSL 안의 Linux 사용**: Linux x64 Python과 Linux용 Quartus(`linux64`)를 씁니다. USB 포워딩이나 접근 가능한 JTAG 서버가 필요합니다.
   ```bash
   juart --quartus-root /opt/intelFPGA/quartus --shell /bin/bash
   ```

---

## 4. 모드, 상태 줄, 명령

### 4.1 상태 줄

상태 줄은 입력 줄(전송 컨텍스트에서는 `TX>`, 명령 컨텍스트에서는 `:`) 바로 위에 있으며 세션의 현재 상태를 보여 줍니다. 받은 데이터는 `[RX]` 줄로, `juart`의 메시지는 `[juart]` 줄로 그 위에 차례로 출력됩니다.

텍스트 표시에서는 바이트가 어떻게 나뉘어 도착하든 `juart`가 받은 데이터를 한 줄씩 출력합니다. CR, LF, CRLF는 모두 줄 끝 하나로 처리합니다. 프롬프트처럼 줄 끝이 없는 텍스트는 새 데이터가 0.1초 동안 오지 않을 때, 4096바이트에 이를 때, `[juart]` 메시지를 출력하기 직전, 표시 형식이나 연결 상태가 바뀔 때 출력됩니다. 16진수 표시에서는 읽기 한 번마다 한 줄을 출력합니다.

```text
[connected] [buffer] [TRANSMIT] [pending 12 bytes] [log on] [view text]
```

| 항목 | 값 |
| --- | --- |
| 연결 상태 | `disconnected`, `connecting`, `connected`, `disconnecting`, `error` |
| 전송 모드 | `direct`(시작할 때) 또는 `buffer` |
| 입력 컨텍스트 | `TRANSMIT`, `COMMAND`, `SHELL` |
| 대기 중인 바이트 수 | `buffer` 모드 편집기에 있는 바이트 수. 0~4096 |
| 진행 상황(작업 중에만 표시) | 전송하는 동안 `[sending <accepted>/<requested>]`, 메모리 명령이 실행되는 동안 `[memory busy; Ctrl+C cancels; input discarded]`, 매크로가 실행되는 동안 `[macro busy; Ctrl+C cancels; input discarded]`(§5.5) |
| 로그 | `log on` 또는 `log off` |
| 수신 표시 형식 | `view text` 또는 `view hex` |

### 4.2 명령과 키

어느 모드에서든 `:`을 누르면 명령 줄이 열립니다. 명령에는 파일 이름을 포함해 출력 가능한 Unicode를 입력하거나 붙여넣을 수 있으며, Unicode 정규화는 하지 않습니다. 출력 가능 여부는 Python의 `str.isprintable()`을 따르며 제어 문자, 출력 불가능한 문자, 서로게이트, Unicode 줄·문단 구분자는 거부합니다. 붙여넣은 Tab은 문자 그대로 들어가고, `Tab` 키를 누르면 명령 완성이 실행됩니다. `direct`와 `buffer` 모드의 UART 입력은 출력 가능한 ASCII와 Tab을 받습니다(§4.3).

| 명령 또는 키 | 동작 |
| --- | --- |
| `:c` / `:connect` | 선택한 JTAG UART에 연결합니다. |
| `:d` / `:disconnect` | JTAG UART를 해제합니다. `juart`는 열린 채로 있고, 보내지 않은 입력도 그대로 남습니다. |
| `:r` / `:reconnect` | 연결을 끊었다가 다시 연결합니다. |
| `:s` / `:status` | 연결 상태, 모드, 입력 컨텍스트, 대기 중인 바이트 수, 진행 상황, 표시 형식, 로그, 셸, 마지막 오류를 출력합니다. |
| `:i` / `:info` | 드라이버, 케이블, 디바이스, 인스턴스, 상태와 `metadata.<name>` 형식의 드라이버 세부 정보를 한 줄에 `key: value` 하나씩 출력합니다. |
| `:h` / `:help` | 명령과 키 조작 요약을 출력합니다. |
| `:q` / `:quit`, `Ctrl+C` | 연결을 끊고 로그를 멈춘 뒤 종료합니다. `buffer`에 남아 있던 입력은 버리고, 그 바이트 수를 표시합니다. 메모리 명령이나 매크로가 실행 중일 때 `Ctrl+C`는 취소를 요청하며 `juart`는 계속 실행됩니다(§5.4~5.5). |
| `:direct`, `:buffer` | 전송 모드를 바꿉니다. `:direct`로 바꾸려면 편집기가 비어 있어야 합니다. 먼저 `Enter`로 보내거나 `Esc`로 지웁니다. |
| `:hex <pairs>` | 공백으로 구분한 두 자리 16진수로 1~4096바이트를 보냅니다. 아무것도 덧붙이지 않습니다. `buffer` 편집기가 비어 있어야 합니다. |
| `:view text`, `:view hex` | 받은 바이트의 표시 형식을 고릅니다. `text`는 출력 가능한 ASCII, Tab, CR, LF를 그대로 보여 주고 나머지 바이트는 `\xNN`으로 표시합니다. `hex`는 대문자 16진수 두 자리씩 표시합니다. |
| `:mset <instance> <file>` / `:memset <instance> <file>` | 이미 있는 `.mif` 또는 `.hex` 파일을 메모리 인스턴스에 씁니다(§5.4). `:memeset`도 쓸 수 있습니다. |
| `:mget <instance> <file>` / `:memget <instance> <file>` | 메모리 인스턴스를 새 `.mif` 또는 `.hex` 파일로 읽어 냅니다(§5.4). |
| `:log start <path>` | 새 파일에 JSONL 로그를 기록하기 시작하고 `Logging to <absolute path>.`를 출력합니다. 공백이 있는 경로는 따옴표로 감쌉니다. 맨 앞의 `~`는 홈 디렉터리를 뜻합니다. |
| `:log stop` | 로그를 닫고 마지막으로 기록한 시퀀스 번호를 출력합니다. 기록 중인 로그가 없으면 `Logging is not active.`를 출력합니다. |
| `:macro list`, `:macro show <name>`, `:macro run <name> [arg ...]` | `--macro-file`로 불러온 매크로 목록이나 정의를 보거나, 인수를 전달해 실행합니다(§5.5). |
| `:! <command>`, `:!` | 셸 명령 하나를 실행하거나 대화형 셸을 엽니다. 세션의 연결이 끊긴 상태여야 합니다. |
| 그 밖의 이름 | `juart`는 `Unknown command: <name>. Use :help for available commands.`를 출력합니다. |
| `::` | `direct` 모드에서는 `:` 문자 자체를 보내고, `buffer` 모드에서는 입력란에 넣습니다. |
| `Esc` | 명령 줄에서는 입력을 취소합니다. `buffer` 모드에서는 편집기를 비웁니다. |
| `Backspace`, `Delete`, `Left`, `Right`, `Home`, `End` | `buffer` 줄이나 명령 줄을 편집합니다. `direct` 모드에서 `Backspace`는 `0x08`을 보냅니다. |
| 명령 줄에서 `Tab`, `Up`, `Down` | 명령 이름, `:view`와 `:log`의 인수, `:macro`의 하위 명령과 매크로 이름을 완성합니다(후보가 여러 개이면 `Completions: ...` 출력). 최근 100개의 성공한 명령 가운데서 불러옵니다. `:!`, `:hex`, `:log`, `:macro`, 메모리 명령, 실패한 명령은 기록에 남지 않습니다. |

### 4.3 `direct` 모드와 `buffer` 모드에서 전송되는 바이트

| 입력 | `direct` 모드 | `buffer` 모드 |
| --- | --- | --- |
| 출력 가능한 ASCII(`0x20`~`0x7E`) | 바로 보냅니다. `juart`는 입력한 문자를 화면에 표시하지 않습니다. | 커서 위치에 넣습니다. 최대 4096바이트. |
| `Tab` | `0x09`를 보냅니다. | `0x09`를 넣습니다. |
| `Enter` | CR(`0x0D`)을 보냅니다. | 편집한 바이트만 보냅니다. 편집기가 비어 있으면 아무것도 보내지 않습니다. |
| `Backspace` | `0x08`을 보냅니다. | 커서 앞의 한 글자를 지웁니다. |
| `Ctrl+D` | `0x04`를 보냅니다. | 무시합니다. |
| CR이나 LF를 보내고 싶을 때 | `Enter`로 CR, `:hex 0a`로 LF를 보냅니다. | 편집기를 비운 뒤 `:hex 0d` 또는 `:hex 0a`를 씁니다. |
| 명령 줄 밖의 비 ASCII 텍스트 | 거부하며 UTF-8로 인코딩하지 않습니다. | 거부하며 UTF-8로 인코딩하지 않습니다. |
| 출력 가능한 텍스트와 Tab으로 된 한 줄 붙여넣기 | 전송 컨텍스트에서는 ASCII와 Tab, 명령 컨텍스트에서는 출력 가능한 Unicode와 Tab을 받습니다(§4.2). | 전송 컨텍스트에서는 ASCII와 Tab, 명령 컨텍스트에서는 출력 가능한 Unicode와 Tab을 받습니다(§4.2). |
| 해당 시점의 컨텍스트에서 유효하지 않은 문자가 있는 붙여넣기 | 바이트를 보내거나 편집기·컨텍스트를 바꾸기 전에 전체를 거부합니다. | 바이트를 보내거나 편집기·컨텍스트를 바꾸기 전에 전체를 거부합니다. |

`juart`는 `:`과 `::`에 따른 컨텍스트 전환까지 고려해서 붙여넣기 전체를 먼저 검증합니다. 예를 들어 `:macro run load_memory DMEM "images/更新.mif"`를 붙여넣으면 명령 줄을 열고 파일 이름을 받지만, `::更新`는 전송 컨텍스트로 돌아가므로 전체를 거부합니다.

- 연결이 끊긴 상태에서 `buffer` 모드로 입력한 텍스트는 편집기에 남습니다. `:c` 다음에 `Enter`를 누르면 전송됩니다.
- `buffer` 또는 `:hex` 전송이 진행되는 동안에는 편집, 새 전송, 모드 전환을 거부하고 `Busy sending; ...` 메시지를 출력합니다. 전송이 끝나면 다시 쓸 수 있습니다.

### 4.4 번들 에코 디자인과 바이트 `0x04`

바이트의 의미는 FPGA에 올라간 디자인이 정합니다. 번들 디자인 두 개는 다음과 같이 동작합니다.

- 받은 바이트를 하나씩 그대로 되돌려 씁니다. `buffer` 모드에서 `abc`를 보내면 `61 62 63`이 전송되고 같은 3바이트가 돌아옵니다.
- 바이트 `0x04`도 되돌려 쓰지만, 디자인은 그 뒤 정지 상태에 들어가 UART 데이터를 더 읽지도 쓰지도 않습니다. `direct` 모드의 `Ctrl+D`와 `:hex 04`는 모두 이 바이트를 보냅니다.
- `KEY[1]`을 누르면 디자인이 에코 동작으로 돌아옵니다. 이때 에코 상태 머신과 디자인의 UART FIFO가 리셋되어, FIFO에 남아 있던 바이트는 버려집니다.
- `LEDR[9:8]`은 상태 머신 값을 표시합니다. `0`은 읽는 중, `1`은 쓰는 중, `2`는 정지입니다.
- `echo`에서는 `HEX1`과 `HEX0`에 마지막으로 받은 바이트가 표시됩니다. `abc` 다음에는 `63`, `direct` 모드에서 `Enter`를 누른 다음에는 `0D`가 됩니다.

---

## 5. 작업 절차

### 5.1 세션을 유지한 채 FPGA 다시 프로그래밍하기

`quartus_pgm` 같은 다른 도구가 케이블을 써야 할 때 따르는 절차입니다.

1. *(선택)* `:buffer`로 바꿉니다. 편집기의 초안은 그대로 유지됩니다.
2. JTAG UART를 해제합니다.
   ```text
   :d
   ```
   상태 줄이 `[disconnected]`로 바뀝니다.
3. 셸을 통해 프로그래머를 실행합니다.
   ```text
   :! quartus_pgm -c "USB-Blaster [USB-0]" -m JTAG -o "p;path/to/design.sof"
   ```
   셸 안에서 `Ctrl+C`는 실행 중인 명령으로 전달되고, `juart`는 열린 채로 있습니다.
4. `juart`는 `Shell exited with status 0.`를 출력하고 모드와 초안을 되돌려 놓습니다. 아무것도 전송되지 않습니다.
5. 다시 연결합니다.
   ```text
   :c
   ```
6. 초안을 보내고 싶을 때 `Enter`를 누릅니다.

### 5.2 JSONL 로그 기록하기

1. 새 파일에 로그를 기록하기 시작합니다. 이미 있는 파일은 거부합니다.
   ```text
   :log start "logs/run-01.jsonl"
   ```
   `juart`는 `Logging to <absolute path>.`를 출력하고, 상태 줄에 `[log on]`이 표시됩니다.
2. UART를 사용합니다. 파일의 한 줄이 JSON 레코드 하나이며, `timestamp`(UTC, 마이크로초), `sequence`, `event`, `driver`, `target`(`cable`, `device`, `instance`)과 이벤트별 항목이 들어갑니다.
   - `state`: `state`와 `code`. 연결 상태가 바뀔 때마다, 그리고 로그를 시작할 때 기록됩니다. 실패한 뒤의 `code`는 원인을 나타냅니다(§6.2).
   - `tx`: `data`. 드라이버가 받아들인 바이트를 소문자 16진수로 적은 값
   - `rx`: `data`. 받은 바이트를 소문자 16진수로 적은 값
   - `send_result`: `requested`, `accepted`, `uncertain`
3. 로그를 멈춥니다.
   ```text
   :log stop
   ```
   `juart`는 `Log stopped: last sequence N, unwritten 0.`를 출력합니다.

`:!` 셸이 실행되는 동안에도 로그 기록은 계속됩니다. 그 셸에서 `Ctrl+C`를 눌러도 멈추지 않습니다. `juart`가 종료할 때나 종료 시그널(§2.3)을 받았을 때는 마지막 레코드까지 기록한 뒤 파일을 닫습니다.

> **개인정보**: `tx`와 `rx`에는 장치와 주고받은 내용이 그대로 들어갑니다. 로그 파일은 이를 감안해 보관하고 공유하세요. 편집기 초안, 명령 기록, 셸 명령 문자열은 로그에 들어가지 않습니다.

### 5.3 `:hex`로 바이트 그대로 보내기

1. 세션이 `[connected]`이고, 진행 중인 전송이 없으며, 상태 줄에 `pending 0 bytes`가 표시되어 있는지 확인합니다(편집기는 `Esc`로 비웁니다).
2. 1~4096바이트를 보냅니다.
   ```text
   :hex 61 62 63 0d
   ```
3. *(선택)* `:view hex`로 바꾸면 돌아온 바이트가 16진수로 표시됩니다.

### 5.4 인시스템 메모리 읽고 쓰기

`:mget`은 메모리 인스턴스를 파일로 읽어 내고, `:mset`은 파일을 메모리 인스턴스에 씁니다. 여기서는 번들 `echo_memory` 디자인의 인스턴스 `DMEM`을 예로 듭니다.

1. 현재 내용을 새 파일로 읽어 냅니다.
   ```text
   :mget DMEM "dumps/before.mif"
   ```
2. 이미 있는 파일을 메모리 인스턴스에 씁니다(`:memset`도 같은 명령입니다).
   ```text
   :mset DMEM "images/update.mif"
   ```
3. 또 다른 새 파일로 다시 읽어 낸 뒤, 원하는 도구로 파일을 비교합니다.
   ```text
   :mget DMEM "dumps/after.mif"
   ```

**규칙**

- 명령은 세션의 케이블을 씁니다. `--cable`로 지정한 케이블이거나 세션이 연결한 케이블입니다. 다른 케이블이 연결되어 있어도 됩니다. 둘 다 없는 세션에서는 연결된 케이블이 정확히 하나여야 합니다.
- FPGA는 그 케이블 체인에 있는 유일한 디바이스입니다. 디바이스가 그보다 많으면 `--device`를 어떻게 지정했든 명령은 전송 전에 멈춥니다.
- 인스턴스 이름은 메모리 인스턴스 정확히 하나와 일치해야 합니다. 대소문자를 구분합니다. `*`, `?`, `[`, `]`, `\` 문자는 거부합니다. 일치하는 인스턴스가 없거나 여러 개이면, 찾은 인스턴스 목록이 `index: name (depth x width)` 형식으로 메시지에 나옵니다.
- 파일 이름은 소문자 `.mif` 또는 `.hex`로 끝납니다. 공백이 있는 경로는 따옴표로 감쌉니다. 맨 앞의 `~`는 홈 디렉터리를 뜻합니다. 상대 경로는 `juart`를 실행한 디렉터리를 기준으로 하며, Windows Python에는 Windows 경로를 씁니다.
- `:mset`은 이미 있는 파일을 읽습니다. `juart`는 전송을 시작하기 전에 파일을 복사해 두므로, 나중에 파일을 고쳐도 실행 중인 명령에는 영향이 없습니다.
- `:mget`은 이미 있는 디렉터리에 새 파일을 만듭니다. 이미 있는 파일은 거부합니다. 대상 파일 시스템은 NTFS, ext4, APFS처럼 하드 링크를 지원해야 합니다. `juart`는 UART를 해제하기 전에 그 디렉터리에 `.juart-memory-<random>.probe`와 `.juart-memory-<random>.probe-link`를 만들었다 지워서 이를 확인합니다. Linux와 macOS에서는 새 파일을 소유자만 읽고 쓸 수 있습니다(모드 0600).
- 진행 중인 전송이 없을 때 명령을 시작합니다.

**UART 처리**

`juart`는 JTAG UART를 해제하고 전송을 수행한 뒤, UART가 연결되어 있었다면 다시 연결합니다. 연결이 끊겨 있던 세션은 끊긴 채로 남습니다. 모드와 `buffer` 초안은 유지되며 아무것도 전송되지 않습니다. 재연결 실패는 메모리 작업 결과와 따로 표시됩니다. `:s`로 상태를 확인하고 `:c`로 연결하세요. 쓰기 메시지는 `Memory memeset:`으로, 읽기 메시지는 `Memory memget:`으로 시작합니다.

**전송하는 동안**

- 스크립트의 출력이 터미널에 표시됩니다. 출력이 1 MiB를 넘거나 실행이 `--memory-timeout`의 시간(기본값 120초, §2.4)을 넘으면 명령이 멈춥니다.
- `Ctrl+C`로 명령을 취소할 수 있습니다. 그 밖의 키 입력과 붙여넣기는 버려집니다.
- 도중에 멈추거나 취소한 `:mset`은 파일의 일부만 썼을 수 있습니다. `juart`는 `Memory may be partially modified; read back before retrying. No automatic retry.`를 출력합니다. 다음에 쓰기 전에 인스턴스를 다시 읽어 확인하세요.

**계정마다 소유자 하나**

OS 계정마다 `juart` 프로세스 하나가 하드웨어를 점유합니다. 연결된 세션은 연결을 끊을 때까지 계속 점유하므로, 두 번째 `juart`에서 메모리 명령을 실행하려면 첫 번째가 연결을 끊어야 합니다. `juart` 0.1.x와 다른 JTAG 프로그램은 이 방식을 따르지 않습니다. 메모리 명령을 실행하기 전에 이들을 종료하고, 업그레이드하기 전에는 예전 `juart` 세션을 모두 종료하세요.

점유 기록은 Linux와 macOS에서는 `XDG_STATE_HOME/juart`(`XDG_STATE_HOME`이 설정되지 않았거나 비어 있거나 상대 경로이면 `~/.local/state/juart`)에, Windows에서는 `%LOCALAPPDATA%\juart`에 저장됩니다. 이 파일들은 그대로 두세요. `juart`는 이 디렉터리와, 그 위쪽에 아직 없는 디렉터리를 본인 전용으로 만듭니다(Linux와 macOS에서는 모드 0700). 거기까지 가는 경로의 디렉터리는 모두 다른 계정이 바꿔치기할 수 없어야 합니다. Linux와 macOS에서는 소유자가 본인이나 root이고 소유자만 쓸 수 있는 디렉터리이거나, `/tmp`처럼 스티키 비트가 설정된 디렉터리입니다. 그렇지 않으면 `juart`는 `Memory state directory ancestry cannot be trusted: ...` 뒤에 문제가 된 디렉터리를 출력합니다. 그 디렉터리의 소유자와 권한을 고치거나, `XDG_STATE_HOME`(Windows에서는 `LOCALAPPDATA`)에 본인 계정만 수정할 수 있는 디렉터리를 설정하세요.

`juart`는 시스템 임시 디렉터리에 작업 파일을 둡니다. 이 디렉터리는 본인 전용이거나 `/tmp`처럼 스티키 비트가 설정된 디렉터리여야 합니다.

메모리 명령이 실행되는 도중에 `juart`가 강제 종료되면 전송도 함께 멈추고, 중단된 명령의 기록이 남습니다. 다음에 시작한 `juart` 세션의 연결은 `An unreconciled memory journal blocks hardware access.`가 들어 있는 메시지와 함께 실패하고, `--list-cables`도 같은 오류를 보고합니다. 그 세션에서 `:d`를 실행하면, 예전 프로세스가 모두 사라진 뒤에 기록이 지워지고 `Recovered an interrupted memory operation; its hardware result is unknown.`이 출력됩니다. 그다음 `:c`로 연결합니다. 다른 `juart` 프로세스가 아직 하드웨어를 점유하고 있는 동안에는 `:d`가 `Another juart process holds the hardware; its memory operation record remains.`를 출력합니다. 중단된 `:mset` 뒤의 메모리 내용은 알 수 없으므로 다시 읽어 확인하세요.

**Linux**

메모리 명령에는 커널 5.3 이상과, 사용할 수 있는 `pidfd_open` 및 `pidfd_send_signal`이 필요합니다. `juart`는 전송을 시작하기 전에 이를 확인합니다.

**macOS의 파일 처리**

macOS에서는 `juart`가 Quartus의 동작에 맞춰 입력 파일을 직접 해석하고 덤프를 씁니다.

- MIF의 `ADDRESS_RADIX`와 `DATA_RADIX` 기본값은 `HEX`입니다. `DEC` 데이터는 부호가 있는 값입니다.
- MIF의 `WIDTH`와 `DEPTH`는 필수이며, `WIDTH`는 인스턴스의 폭과 같아야 합니다. 파일의 `DEPTH`가 더 작으면 나머지 워드는 0이 되고, 더 크면 앞쪽 워드만 쓰입니다.
- 파일에 없는 주소는 0이 됩니다. 같은 주소에는 나중 대입이 우선합니다. `[a..b] : v0 v1;`은 값 목록을 범위 전체에 반복합니다.
- Intel HEX에서는 각 워드의 하위 `WIDTH` 비트만 쓰이고, 깊이를 넘는 워드는 무시됩니다. 폭이 8의 배수이면 레코드 하나에 워드를 여러 개 담을 수 있습니다. `.hex` 파일의 한 줄은 가장 긴 Intel HEX 레코드와 같은 521자까지입니다.
- 그 밖의 폭에서는 HEX 데이터 레코드 하나에 워드 하나만 담습니다. 여러 개가 담긴 레코드는 거부합니다. Intel HEX는 최대 2,040비트 워드 폭까지 지원하며, 그보다 넓은 인스턴스(최대 4,095비트)에는 `.mif`를 씁니다.
- 입력 파일은 최대 64 MiB, 인스턴스는 최대 16,777,216워드, 4,095비트입니다. 대입으로 쓰이는 워드의 합계가 67,108,864개를 넘는 파일과, 주소 개수보다 값이 많은 MIF 범위 지정은 거부합니다.
- 전체 덤프가 64 MiB를 넘을 수 있는 인스턴스는 전송 전에 거부합니다. 예를 들어 32비트에서 1,398,098워드를 넘거나 1비트에서 3,947,573워드를 넘는 경우입니다.
- SLD 버전 1과 2의 메모리 노드를 지원합니다. 현재 Quartus가 만드는 것은 버전 2입니다. 버전 0 노드는 받지 않으며, 현재 Quartus로 디자인을 다시 빌드하라는 메시지가 나옵니다.
- DE0-CV에서 드라이버는 32비트 워드를 초당 약 5,000개 읽고 약 8,500개 씁니다.

### 5.5 명령 매크로

명령 매크로와 Unicode 명령 입력은 0.4.0 이상 버전에 들어 있습니다.

매크로는 위치 매개변수를 받아 일련의 명령을 순서대로 실행합니다. 대화형 세션을 시작할 때 TOML 파일을 지정해 불러옵니다.

```bash
juart --macro-file macros.toml
```

`juart`는 연결하기 전에 파일을 한 번 읽고 검증한 뒤, 파일에 매크로가 1개 이상 정의되어 있으면 `Loaded N macro(s). Use :macro list, :macro show NAME or :macro run NAME [ARG ...].`를(`macros`가 비어 있으면 기본 `--macro-file` 안내를) 출력하며, `:macro run`을 입력할 때만 매크로를 실행합니다. 파일을 고치면 `--macro-file`을 지정해 `juart`를 다시 시작합니다. `--macro-file`은 `--list-drivers`, `--list-cables`, `--copy-examples`와 함께 쓸 수 없습니다.

**메모리 쓰기 정의와 실행**

다음을 `macros.toml`로 저장합니다.

```toml
version = 1

[macros.load_memory]
parameters = ["memory", "file"]
steps = [
  { command = "mset", args = [{ param = "memory" }, { param = "file" }] },
  { command = "status", args = [] },
]
```

대상 메모리 인스턴스에 맞는 유효한 기존 `images/更新.mif`를 준비합니다(§5.4). 매크로 파일을 지정해 `juart`를 시작한 뒤 정의를 확인하고, 보드 메모리에 쓸 때 실행합니다.

```text
:macro list
:macro show load_memory
:macro run load_memory DMEM "images/更新.mif"
```

`:macro list`는 불러온 매크로 이름을 나열합니다. `:macro show <name>`은 정규화된 명령 이름으로 매개변수와 단계를 출력합니다(`mset`과 `memset`은 `memeset`으로, 매개변수 자리는 `{param=<name>}`으로 표시됩니다). `:macro run <name> [arg ...]`은 `parameters`에 선언한 순서대로 인수를 바인딩합니다. 선언한 매개변수 개수만큼 정확히 전달합니다. `Tab`으로 `:macro` 하위 명령과 매크로 이름을 완성할 수 있습니다.

Windows에서는 같은 작업을 다음처럼 지정합니다.

```text
:macro run load_memory DMEM 'C:\FPGA images\更新.mif'
```

명령 줄에서는 작은따옴표나 큰따옴표로 인수 전체를 감쌀 수 있습니다. 백슬래시는 그대로 유지되며, 백슬래시 이스케이프나 인접한 따옴표 조각 결합은 없습니다. TOML에서는 Windows 경로를 `'C:\FPGA images\更新.mif'`처럼 작은따옴표 리터럴 문자열로 적거나, 큰따옴표 문자열에서 백슬래시를 이스케이프합니다. 매크로 안의 경로를 포함해 상대 경로는 매크로 파일의 위치가 아니라 `juart`를 실행한 디렉터리를 기준으로 하며, 각 명령의 경로 규칙을 따릅니다(§5.4).

**스키마와 지원하는 명령**

TOML 루트 테이블에는 `version = 1`과 `macros`만 둡니다. 각 `[macros.<name>]` 테이블에는 `parameters`(매개변수 이름 배열 또는 `[]`)와 `steps`(단계 테이블 배열)만 둡니다. 각 단계 테이블에는 `command`(`:` 없는 명령 이름)와 `args`(배열)만 둡니다. `args`의 각 항목은 리터럴 문자열이거나 `{ param = "<name>" }`만 허용하며, 후자는 공백이나 따옴표를 다시 해석하지 않고 바인딩된 문자열 하나를 인수 전체로 전달합니다.

| 단계 명령 | `args` 예 |
| --- | --- |
| `connect`, `disconnect`, `reconnect`, `status`, `info`, `help`, `direct`, `buffer` | `[]` |
| `view` | `["text"]` 또는 `["hex"]` |
| `hex` | `["61 62 63 0d"]`(1~4096바이트의 두 자리 쌍을 문자열 하나로 지정) |
| `log` | `["start", "logs/run.jsonl"]` 또는 `["stop"]` |
| `mset` / `memset` / `memeset` | `["DMEM", "images/update.mif"]` |
| `mget` / `memget` | `["DMEM", "dumps/after.mif"]` |

`c`, `s`, `mset`, `memset` 같은 별칭은 정규 명령 이름(`connect`, `status`, `memeset`)으로 정규화됩니다. 각 단계는 대화형 명령과 같은 조건을 확인합니다. 예를 들어 `hex`는 연결된 UART와 비어 있는 `buffer` 편집기가, `log start`는 새 출력 파일이, `mget`은 기존 디렉터리 안의 새 `.mif` 또는 `.hex` 출력 경로가 필요합니다.

- UTF-8 TOML 파일은 최대 256 KiB이며 매크로를 최대 64개까지 정의할 수 있습니다. 각 매크로는 1~64단계, 매개변수는 최대 16개입니다. 리터럴이나 호출 시 전달하는 각 인수 문자열은 UTF-8 기준 최대 16 KiB이며 NUL, CR, LF를 포함하지 않습니다.
- 매크로와 매개변수 이름은 `[a-z][a-z0-9_-]{0,31}`에 맞아야 합니다. 매개변수 이름은 중복되지 않고, 선언한 매개변수는 적어도 한 번은 쓰며, 참조하는 이름은 반드시 선언되어 있어야 합니다.
- 알 수 없는 필드, 잘못된 타입, 알 수 없는 명령, 잘못된 인수 개수는 거부합니다. 인수 값에는 숫자나 불리언 대신 TOML 문자열을 씁니다.
- 단계에서는 위 표에 있는 명령을 씁니다. 셸(`!`), 종료(`quit` 또는 `q`), 중첩된 `macro` 단계는 거부합니다. 명령 이름은 고정된 문자열이며, 매개변수 참조는 인수 전체를 대체하고, 단계는 반복, 대기, 수신 내용 매칭 없이 순서대로 한 번씩 실행됩니다.

**실행, 실패, 취소**

`:macro run`을 시작하면 `juart`는 1단계를 실행하기 전에 모든 매개변수를 바인딩하고 모든 단계의 인수를 검증하므로, 뒤쪽 단계에 유효하지 않은 인수가 있으면 어느 단계도 실행하지 않고 멈춥니다. 파일과 하드웨어 확인은 각 단계 직전에 수행하므로, 앞의 `mget` 단계가 만든 파일을 뒤의 `mset` 단계 입력으로 쓸 수 있습니다.

단계는 하나씩 순서대로 실행됩니다. 메모리 단계는 대화형 `:mset`, `:mget`과 같은 하드웨어 리스, 가드 확인, 파일 준비, 정리, UART 재연결 규칙을 따릅니다(§5.4). `hex` 단계는 드라이버가 모든 바이트를 받아들일 때까지 기다린 뒤 다음 단계를 시작합니다. FPGA에서 돌아오는 수신 바이트는 기다리지 않습니다. 단계, 전송 작업, 정리 가운데 하나라도 실패하면 매크로 실행은 그 단계에서 멈춥니다. 이미 끝난 단계의 효과는 그대로 남고, 받아들여진 바이트는 다시 보내지 않으며, 중단된 `:mset`은 파일의 일부만 썼을 수 있습니다.

매크로가 실행되는 동안 상태 줄에는 `[macro busy; Ctrl+C cancels; input discarded]`가 표시되고, 받은 데이터는 계속 표시되며, `Ctrl+C`를 제외한 키 입력과 붙여넣기는 버려집니다. `Ctrl+C`는 `juart`를 종료하는 대신 매크로를 취소합니다. 실행 중인 메모리 전송은 취소하고 정리하며, 그 밖의 실행 중인 단계는 현재 작업을 마친 뒤 다음 단계로 넘어가지 않습니다. `buffer` 초안과 커서 위치는 그대로 유지됩니다. 종료 시그널(§2.3)은 정리가 끝날 때까지 기다리며 UART를 끊긴 상태로 둡니다.

`juart`는 각 단계를 시작할 때 `Macro <name>: step <i>/<n> (<command>).`를, 실행이 끝날 때 `Macro <name>: completed.` 또는 `Macro <name> stopped at step <i> (<command>): <reason>.`를 출력합니다. 고정된 단계 시작 알림과 완료 알림에는 인수 값을 포함하지 않지만, 실패 시 `<reason>`에는 실패한 명령의 오류 메시지가 들어가므로 파일 경로처럼 인수에서 비롯된 값이 포함될 수 있습니다. `:macro` 명령은 명령 기록에 남지 않습니다.

---

## 6. 문제 해결

### 6.1 전송과 입력 오류

| 메시지 | `juart`의 동작 | 조치 |
| --- | --- | --- |
| `Send stopped: accepted 0/N, uncertain=False; buffer retained for explicit retry.` | 아무것도 보내지 않았고, 편집기의 줄을 그대로 두었습니다. | `:r` 등으로 연결을 바로잡은 뒤 `Enter`를 누릅니다. |
| `Send stopped: accepted 0/N, uncertain=False; queued direct input discarded.` | `direct` 모드에서 아무것도 보내지 않았고, 전송을 기다리던 키 입력을 버렸습니다. | `:r` 등으로 연결을 바로잡은 뒤 다시 입력합니다. |
| `Send stopped: accepted 0/N, uncertain=False. Retry explicitly: :hex ...` | 아무것도 보내지 않았고, 다시 실행할 명령을 출력했습니다. | 연결을 바로잡은 뒤, 출력된 `:hex` 명령을 실행합니다. |
| `Send stopped: accepted A/N, uncertain=... Snapshot: ... Re-enter deliberately; no automatic replay.` | 드라이버가 `A`바이트를 받아들였거나, 몇 바이트를 받아들였는지 확정할 수 없습니다. 편집기를 비우고 보내려던 내용을 출력했습니다. | 장치 상태를 확인한 뒤, 나머지 바이트를 직접 다시 입력합니다. |
| `Transport failed: Write made no progress.` | `--write-timeout` 시간 안에 한 바이트도 받아들여지지 않아 연결을 닫았습니다. | 디자인이 JTAG UART를 읽고 있는지 확인한 뒤 `:c`를 실행합니다. `--write-timeout`으로 기다리는 시간을 늘릴 수 있습니다(§2.4). |
| `Transport failed: ...` | 드라이버 오류가 나서 연결을 닫았습니다. 상태는 `error`를 거쳐 `disconnected`가 됩니다. | 케이블과 보드를 확인하고, `:s`로 상태를 본 뒤 `:c`를 실행합니다. |
| `Only printable characters are accepted in commands.` | 출력 불가능한 명령 문자를 거부했습니다. | 출력 가능한 문자를 씁니다(§4.2). |
| `Paste rejected: use single-line printable characters/Tab in commands without CR/LF.` | 명령 컨텍스트에서 유효하지 않은 문자가 있어 붙여넣기 전체를 거부했습니다. | 제어 문자, 줄바꿈, 그 밖의 출력 불가능한 문자를 뺍니다. 붙여넣은 Tab은 허용됩니다. |
| `Only printable ASCII is accepted.`, `Only printable ASCII and Tab are accepted.` | 전송 컨텍스트에서 비 ASCII 문자나 지원하지 않는 제어 입력을 거부했습니다. | 데이터 입력에는 ASCII/Tab을, 바이트를 직접 지정할 때는 `:hex`를 씁니다. |
| `Paste rejected: use single-line printable ASCII/Tab without CR/LF.` | `::` 뒤를 포함해 전송 컨텍스트에서 유효하지 않은 문자가 있어 붙여넣기 전체를 거부했습니다. | UART 데이터에는 ASCII/Tab을 쓰고, 출력 가능한 Unicode 파일 이름은 명령 줄에 입력합니다. |

### 6.2 연결과 드라이버 오류

| 메시지 또는 증상 | 원인 | 조치 |
| --- | --- | --- |
| `Quartus requires native Windows x64 or Linux x64 Python and matching libraries.` | `juart`를 실행하는 Python이 x64 Windows용도 x64 Linux용도 아닙니다. | x64 Python을 설치합니다. macOS에서는 `macos` 드라이버를 씁니다. |
| `Set --quartus-root or QUARTUS_ROOTDIR to the Quartus installation directory; ...` | Quartus 디렉터리가 설정되어 있지 않고, `PATH`에도 Quartus의 `jtagconfig`나 `quartus_stp`가 없습니다. | 둘 중 하나를 설정하거나, Quartus 도구를 `PATH`에 넣습니다(§2.1). |
| `Missing Quartus x64 libraries/tools: ...` | 지정한 디렉터리에 §1.1의 파일이 없습니다. | 올바른 디렉터리를 지정하고 `--list-drivers`로 확인합니다. |
| `Unable to connect to the local JTAG server; ...` | Quartus JTAG 서버가 실행되고 있지 않습니다. | 같은 Quartus의 `jtagconfig --debug`를 실행합니다. Linux에서는 `jtagd`를 시작합니다. |
| `Cable unavailable; ...`, `Cable unplugged; ...`, `JTAG board unavailable; ...` | 케이블이나 보드가 빠져 있거나, 전원이 꺼져 있거나, 드라이버 또는 권한이 없습니다. | 전원과 배선을 확인하고, `--list-cables`에 케이블이 나오는지 본 뒤 `:c`를 실행합니다. |
| `No JTAG cable found. ...` | 케이블이 연결되어 있지 않거나, OS 드라이버나 JTAG 서버가 케이블을 인식하지 못합니다. macOS에서는 USB-Blaster II가 연결되어 있으면 메시지가 그 사실을 알려 줍니다(§7.1). | 케이블과 그 드라이버를 확인하고, `--list-cables`에 케이블이 나오는지 본 뒤 `:c`를 실행합니다. |
| `Several JTAG cables found: ... Select one with --cable.` | 케이블이 여러 개 연결되어 있습니다. 메시지에 그 목록이 나옵니다. | 목록에 있는 식별자 하나를 `--cable`로 지정합니다. |
| `Requested cable ... is unavailable; ...`(Windows, Linux), `Cable ... is not connected; ...`(macOS) | `--cable`로 지정한 식별자와 일치하는 케이블이 연결되어 있지 않습니다. | `--list-cables`를 실행하고 현재 식별자를 지정합니다. |
| `No JTAG UART found on ...; is the FPGA programmed with a design that contains a JTAG UART?` | FPGA가 구성되지 않았거나 현재 디자인에 JTAG UART가 없습니다. USB를 뽑을 때 보드 전원도 꺼지면 SRAM에 올린 디자인이 사라집니다. | JTAG UART가 들어 있는 디자인을 올리거나 다시 올린 뒤(§1.4) `:c`를 실행합니다. macOS에서 이전 케이블 ID가 연결되어 있지 않다고 나오면 현재 ID로 다시 실행합니다(§2.2). |
| `Several JTAG UARTs found: ... Select one with --device and --instance.` | 체인에 JTAG UART가 여러 개 있습니다. 메시지에 디바이스와 인스턴스 쌍의 목록이 나옵니다. | 목록에 있는 쌍 하나를 `--device`와 `--instance`로 지정합니다. |
| `No JTAG UART with instance N on ...`(Windows, Linux), `No JTAG UART with --instance N on ...`(macOS) | `--instance`로 지정한 번호의 JTAG UART가 없습니다. 메시지에 찾은 것의 목록이 나옵니다. | 목록에 있는 번호를 지정합니다. |
| `No UART matches --device and --instance; ...`, `Multiple cables available; ...`, `Multiple UARTs available; ...` | Quartus 라이브러리가 지정한 `--cable`, `--device`, `--instance`에 해당하는 JTAG UART를 하나로 정하지 못했습니다. | 지정한 값을 `jtagconfig --debug`의 출력과 비교합니다(§2.2). |
| `--device N is outside the JTAG chain of M device(s).`(macOS) | `--device` 값이 체인의 디바이스 수보다 큽니다. | 1부터 M까지의 위치를 지정합니다. |
| `Incomplete UART scan at device N: ...`(macOS) | 드라이버가 그 디바이스의 SLD 허브를 읽지 못했습니다. | JTAG UART가 있는 FPGA의 위치를 `--device`로 지정해서 그 디바이스만 스캔하게 합니다. |
| `No JTAG device answered (TDO stuck low); ...` 또는 `(TDO stuck high)`(macOS) | 보드 전원이 꺼져 있거나 케이블이 보드에 연결되어 있지 않습니다. | 전원과 JTAG 연결을 확인한 뒤 `:c`를 실행합니다. |
| `UART is already owned by another program` | 다른 프로그램이 JTAG UART를 열고 있습니다. | 그 프로그램을 닫은 뒤 `:c`를 실행합니다. |
| `UART incompatible with this Quartus library version.` | 디자인의 JTAG UART와 Quartus 라이브러리가 맞지 않습니다. | 디자인을 빌드한 것과 같은 버전의 Quartus를 씁니다. |
| `Missing native library ...` 또는 `Cannot load ...`(macOS) | `libftdi`나 `libusb`가 없거나 다른 아키텍처용으로 빌드되어 있습니다. | Python에 맞는 Homebrew로 `brew install libftdi libusb`를 실행하거나 `JUART_LIBFTDI`와 `JUART_LIBUSB`를 설정합니다(§2.1). |
| `USB-Blaster cable is already in use: ...`(macOS) | 다른 프로그램이 케이블을 쓰고 있습니다. | 그 프로그램을 종료한 뒤 `:c`를 실행합니다. |
| `macOS worker ended unexpectedly ...`(macOS) | 드라이버의 워커 프로세스가 종료되었습니다. 종료 상태를 알 수 있으면 메시지에 나옵니다. | `:c`를 실행하면 새 워커가 시작됩니다. |
| `Connection failed: ... timed out ...` | 연결에 `--connect-timeout`보다 오래 걸렸거나 드라이버가 응답하지 않았습니다. | 케이블과 보드 전원을 확인한 뒤 `:c`를 실행합니다. `--connect-timeout`으로 제한 시간을 늘릴 수 있습니다(§2.4). |
| `... Hardware ownership is busy or uncertain; ...` | 다른 `juart` 세션이 하드웨어를 점유하고 있거나, 아직 실행 중인 프로세스의 메모리 명령 기록이 있습니다. | 다른 세션의 연결을 끊은 뒤 `:c`를 실행합니다. 강제 종료된 프로세스의 기록은 다음에 시작할 때나 `:d`로 지워집니다(§5.4). |
| `Memory state directory ancestry cannot be trusted: ...` | 상태 디렉터리까지 가는 경로에 다른 계정이 바꿔치기할 수 있는 디렉터리가 있습니다. 메시지에 그 디렉터리가 나옵니다. | 그 디렉터리를 고치거나, §5.4에 적힌 대로 `XDG_STATE_HOME`(Windows에서는 `LOCALAPPDATA`)을 설정합니다. |
| `Cannot confirm release ...`, `Release failed; transport ownership is unconfirmed: ...` | 워커 프로세스가 제시간에 종료되지 않았습니다. | 상태 줄이 `[disconnected]`가 될 때까지 `:d`를 다시 실행합니다. |

로그(§5.2)에서는 실패한 뒤에 기록되는 `state` 레코드의 `code`가 원인을 나타냅니다. 이름은 두 드라이버에서 같습니다.

| `code` | 원인 |
| --- | --- |
| `target` | 대상 선택. 케이블이나 JTAG UART가 없거나, 여러 개이거나, 식별자와 일치하는 것이 없거나, 드라이버가 다룰 수 없는 체인 또는 SLD 허브인 경우입니다. |
| `driver` | 케이블. 쓸 수 없거나, 뽑혀 있거나, OS 드라이버나 권한 때문에 막힌 경우입니다. |
| `connection` | 보드와의 연결. 전원이 꺼져 있거나, JTAG가 연결되어 있지 않거나, 쓰는 도중에 연결이 끊긴 경우입니다. |
| `contention` | 다른 프로그램이 케이블이나 JTAG UART를 쓰고 있습니다. |
| `library` | 네이티브 라이브러리나 도구가 없거나 로드할 수 없습니다. |
| `server` | Quartus JTAG 서버가 응답하지 않습니다(`quartus` 드라이버만 해당). |
| `timeout` | §2.4의 제한 시간에 도달했거나 드라이버가 제시간에 응답하지 않았습니다(받아들인 바이트 없이 워커 제한 시간이 만료된 `macos` 쓰기 포함). 드라이버 쓰기가 바이트를 받아들이지 못한 채 돌아와 세션 제한 시간에 도달하면 `stalled`, 세션의 직접 쓰기 타임아웃은 `write_timeout`을 기록하며, `quartus`에서 진행 중인 워커 호출을 쓰기 제한 시간이 중단하면 `cancelled`(워커 정리에 실패하면 `release`)를 기록할 수 있습니다. |

그 밖의 `code`는 실패한 단계를 나타냅니다. `discovery`(`jtagconfig` 스캔), `installation`(쓸 수 있는 Quartus 디렉터리가 없음), `worker`(워커 프로세스가 종료됨), `release`(하드웨어가 사용 중이거나, 중단된 메모리 저널이 막고 있거나, 상태 디렉터리를 신뢰할 수 없음), `release_failed`나 `memory_release_failed`(해제를 확인하지 못함) 등입니다.

### 6.3 로그 오류

- **파일이 이미 있거나 경로가 잘못된 경우**: `:log start`는 이유가 들어 있는 `Log command failed: ...` 한 줄을 출력합니다. UART 세션은 그대로 이어집니다. 새 파일 이름을 지정하세요.
- **이미 로그를 기록하고 있는 경우**: `:log start`는 `Log command failed: logging is already active`를 출력합니다. 먼저 `:log stop`을 실행하세요.
- **기록을 기다리는 레코드가 256개를 넘었거나 디스크 오류가 난 경우**: `last_written`이 포함된 메시지와 함께 로그가 멈추고, UART 세션은 그대로 이어집니다. 디스크 여유 공간과 권한을 확인한 뒤 새 로그 파일로 다시 시작하세요.

### 6.4 메모리 명령 오류

| 메시지 | 원인 | 조치 |
| --- | --- | --- |
| `Memory preflight failed: ...` | `juart`가 UART를 해제하기 전에 명령을 거부했습니다. 인수가 잘못되었거나, 입력 파일이 없거나, 출력 파일이 이미 있거나, 디렉터리가 하드 링크를 지원하지 않거나, 세션이 다른 작업을 하고 있는 경우입니다. UART 상태는 바뀌지 않습니다. | 메시지가 알려 주는 부분을 고친 뒤 명령을 다시 실행합니다. |
| `Memory preflight failed: Cannot prepare memory operation: this Python has no Tcl (tkinter) for memory scripts; ...`(macOS) | `juart`를 실행하는 Python에 Tcl이 없습니다. | Tcl이 포함된 Python으로 `juart`를 설치합니다(§1.3). |
| `juart memory guard: Memory cable '...' (the session's selected cable) was not found. ...` | 세션의 케이블이 더는 연결되어 있지 않습니다. 메시지에 찾은 케이블의 목록이 나옵니다. | 케이블을 다시 연결하거나, 현재 식별자를 `--cable`로 지정해 `juart`를 시작합니다. |
| `juart memory guard: Memory operations without a selected cable require exactly one hardware cable; ...` | 세션의 케이블이 정해지지 않았고, 연결된 케이블이 없거나 여러 개입니다. | `:c`로 연결하거나 `--cable`을 지정해 `juart`를 시작합니다. |
| `juart memory guard: Memory operations require exactly one device` | 케이블 체인에 디바이스가 여러 개 있습니다. | 디바이스가 하나뿐인 체인에서 씁니다(§7.1). |
| `Memory command failed: Memory operations require the sole device (device 1).` | 세션이 1이 아닌 디바이스를 선택했습니다. | 디바이스가 하나뿐인 체인에서 씁니다(§7.1). |
| `juart memory guard: No editable memory instance is named '...' (names are case-sensitive). ...` | 그 이름의 메모리 인스턴스가 없습니다. 메시지에 찾은 인스턴스의 목록이 나옵니다. | 목록에 있는 이름을 대소문자까지 그대로 지정합니다. |
| `juart memory guard: The design has no editable memory instances; ...` | 올라가 있는 디자인에 인시스템으로 편집할 수 있는 메모리 인스턴스가 없습니다. | 번들 `echo_memory`처럼 메모리 인스턴스가 있는 디자인을 올립니다. |
| `juart memory script error: ...` | 메모리 스크립트에서 오류가 났습니다. 이어서 파일 이름과 줄 번호가 들어 있는 Tcl 스택이 출력됩니다. | 스크립트를 고치거나 번들 스크립트를 씁니다. |
| `Memory command failed: ... operation timed out.` | 실행에 `--memory-timeout`보다 오래 걸렸습니다. | 쓰기 뒤라면 인스턴스를 다시 읽어 확인하고, 제한 시간을 늘립니다(§2.4). |
| `Cannot publish memory dump to ...` | 메모리는 읽었지만, 지정한 이름으로 출력 파일을 만들지 못했습니다. | 새 파일 이름을 지정해 `:mget`을 다시 실행합니다. |
| `... has unsupported node version 0; supported versions are 1 and 2 ...`(macOS) | 디자인에 버전 0 메모리 노드가 들어 있습니다. | 현재 Quartus로 디자인을 다시 빌드합니다. |
| `HEX line N: line has ... characters; the longest Intel HEX record has 521`(macOS) | `.hex` 입력 파일에 Intel HEX 레코드보다 긴 줄이 있습니다. | 파일을 고칩니다. |
| `Intel HEX cannot hold W-bit words (limit 2040); use .mif`(macOS) | 메모리 인스턴스의 폭이 Intel HEX 레코드에 담을 수 있는 최대 폭인 2,040비트를 넘습니다. | `.mif` 파일을 대신 씁니다. |

---

## 7. 지원 구성과 테스트한 구성

### 7.1 지원 구성

| 항목 | Windows와 Linux(`quartus` 드라이버) | macOS(`macos` 드라이버) |
| --- | --- | --- |
| 케이블 | Quartus `jtagconfig`에 표시되는 로컬 케이블 | USB-Blaster(USB ID `09fb:6001`~`09fb:6003`) |
| JTAG 체인 | Quartus가 스캔할 수 있는 체인. FPGA는 `--device`로 고릅니다 | Intel/Altera 디바이스 최대 16개. FPGA는 `--device`로 고릅니다 |
| JTAG UART | 세션마다 하나. 인스턴스 0~255 | 세션마다 하나. 인스턴스 0~255 |
| 메모리 명령 | 세션의 케이블을 쓰고, 그 체인에 디바이스 하나. `quartus_stp`가 실행합니다 | 세션의 케이블을 쓰고, 그 체인에 디바이스 하나. 드라이버가 실행합니다 |

- macOS 드라이버는 USB-Blaster II(USB ID `09fb:6010`, `09fb:6810`)를 인식하지만 열지 않습니다. 이 케이블은 `--list-cables`에 나오지 않습니다.
- macOS에서는 체인의 디바이스가 모두 명령 레지스터가 10비트인 Intel/Altera 디바이스입니다.
- macOS 드라이버가 읽는 SLD 허브는 디바이스마다 하나입니다. 중첩된 허브 아래의 노드는 스캔하지 않습니다.
- macOS 드라이버는 JTAG UART 노드를 찾고, 디자인에 있는 그 밖의 SLD 노드는 건너뜁니다. Nios II나 Nios V 디버그 모듈, In-System Sources and Probes, 인시스템 메모리, Signal Tap 등입니다. 구성되지 않은 FPGA처럼 SLD 허브가 없는 디바이스에는 JTAG UART가 없으므로 마찬가지로 건너뜁니다.
- macOS에서는 체인의 모든 디바이스를 스캔합니다. `--device`를 지정하면 그 디바이스만 스캔합니다. SLD 허브를 읽을 수 없는 디바이스가 있으면 연결은 `Incomplete UART scan at device N: ...`으로 멈춥니다.
- Windows와 Linux에서 대상을 자동으로 고르려면 체인의 모든 디바이스가 `jtagconfig --nodes`에서 노드 정보를 돌려주어야 합니다. 노드 정보를 돌려주지 않는 다른 디바이스가 있으면 `--device`와 `--instance`로 대상을 직접 지정합니다.
- 어느 플랫폼에서든 JTAG UART는 디바이스의 SLD 허브 바로 아래에 있고, 그 디바이스 안에서 고유한 인스턴스 번호를 가집니다. 한 디바이스에 인스턴스 번호가 같은 JTAG UART가 두 개 있으면 거부합니다.
- 메모리 명령은 세션의 케이블을 쓰며, 그 체인에 있는 디바이스는 하나여야 합니다(§5.4).
- 하드웨어를 동시에 쓸 수 있는 `juart` 세션은 OS 계정마다 하나입니다.

### 7.2 테스트한 구성

| OS와 드라이버 | 보드 | 케이블 | 확인한 내용 |
| --- | --- | --- | --- |
| Windows, `quartus` 드라이버(Quartus 25.1std) | DE0-CV(Cyclone V 5CEBA4F23C7) | USB-Blaster | UART 세션(Cygwin Bash와 Mintty 터미널 포함), 메모리 명령 |
| macOS arm64, `macos` 드라이버 | DE0-CV(Cyclone V 5CEBA4F23C7) | USB-Blaster(USB ID `09fb:6001`) | UART 에코와 1 MiB 양방향 스트레스. 2, 7, 8, 32, 40비트 RAM 인스턴스를 대상으로 한 `.mif`와 `.hex` 메모리 읽기와 쓰기 |
| Linux, `quartus` 드라이버 | — | — | 유닛 테스트와 CI. 실제 하드웨어에서는 아직 실행하지 않았습니다 |

---

## 8. 개발과 테스트

### 8.1 유닛 테스트와 린트

소스 체크아웃에서 실행합니다.

```bash
uv sync
uv run juart --version
uv run ruff check src tests
uv run ruff format --check src tests
uv run pytest
uv build
```

`uv sync`는 `uv.lock`에 고정된 의존성을 테스트 도구까지 포함해 설치합니다. `uv run juart`는 체크아웃의 코드를 실행합니다. `uv build`는 wheel과 소스 아카이브를 `dist/`에 만듭니다. 기본 테스트 실행에는 보드도 Quartus도 필요 없습니다. 하드웨어나 빌드 산출물을 쓰는 테스트는 §8.2의 변수로 켜기 전까지 건너뜁니다.

uv를 쓰지 않는다면 가상 환경을 만들고 체크아웃을 편집 가능 모드로 설치합니다.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e . pytest pytest-asyncio ruff
.venv/bin/python -m pytest
```

### 8.2 따로 켜는 테스트용 변수

| 변수 | 효과 |
| --- | --- |
| `JUART_RUN_HARDWARE=1` | `tests/test_hardware.py`의 에코 테스트를 켭니다. 실제 보드를 쓰는 테스트이며 두 드라이버 모두에서 실행됩니다(§8.3). |
| `JUART_HARDWARE_CABLE` | 실제 보드 테스트에 쓸 케이블 식별자. `--list-cables`가 출력한 그대로 적습니다. 필수입니다. |
| `JUART_HARDWARE_ROOT` | 실제 보드 테스트에 쓸 Quartus 설치 디렉터리. `quartus` 드라이버에서는 필수입니다. |
| `JUART_HARDWARE_DRIVER` | 실제 보드 테스트에 쓸 드라이버. `--driver`와 같이 `auto`(기본값), `quartus`, `macos` 가운데 하나입니다. |
| `JUART_HARDWARE_DEVICE`, `JUART_HARDWARE_INSTANCE` | 실제 보드 테스트에 쓸 디바이스와 JTAG UART 인스턴스. `quartus` 드라이버의 기본값은 `1`과 `0`입니다. `macos` 드라이버는 케이블에 있는 유일한 JTAG UART를 고릅니다. |
| `JUART_RUN_QUARTUS_MEMORY=1` | Windows와 Linux에서 `tests/test_quartus_memory_hardware.py`를 켭니다. 실제 보드에서 메모리를 썼다가 되돌리는 테스트입니다(§8.4). 위의 `JUART_HARDWARE_*` 변수를 씁니다. |
| `JUART_QUARTUS_MEMORY_INSTANCE` | 그 테스트에 쓸 메모리 인스턴스 이름. 필수입니다. |
| `JUART_RUN_MACOS_MEMORY=1` | macOS에서 `tests/test_macos_memory_hardware.py`를 켭니다. 실제 보드에서 메모리를 썼다가 되돌리는 테스트입니다(§8.4). |
| `JUART_MACOS_MEMORY_INSTANCE` | 그 테스트에 쓸 메모리 인스턴스 이름. 필수입니다. |
| `JUART_MEMORY_GOLDENS` | Quartus가 만든 메모리 덤프가 들어 있는 디렉터리. `tests/test_memfile.py`가 자체 출력을 이 파일들과 비교합니다. |
| `JUART_TEST_WHEEL`, `JUART_TEST_SDIST` | 한 번의 `uv build`로 만든 wheel과 소스 아카이브의 절대 경로. `tests/test_installed_package.py`가 각각을 `UV_OFFLINE=1`로 임시 환경에 설치하고 검사합니다. sdist를 빌드할 때 Hatchling을 쓸 수 있도록 미리 채운 uv 캐시를 `JUART_TEST_UV_CACHE_SEED`로 넘기거나 `UV_OFFLINE=0`을 설정합니다. |
| `JUART_RUN_MACOS_LOADER=1` | macOS에서 Homebrew 라이브러리 두 개를 실제 경로에서 자식 프로세스로 로드합니다. USB에는 접근하지 않습니다. `tests/test_macos_native.py`와 `tests/test_installed_package.py`가 사용합니다. |
| `JUART_RUN_MACOS_FIXTURES=1` | macOS에서 작은 테스트용 라이브러리를 `clang`으로 컴파일하고, 로드에 실패하는 라이브러리가 어떻게 보고되는지 `tests/test_macos_native.py`에서 확인합니다. |

### 8.3 실제 보드 에코 테스트

보드에는 번들 `echo`처럼 받은 바이트를 모두 돌려주는 디자인이 미리 올라가 있어야 합니다. 이 테스트는 보드를 프로그래밍하거나 리셋하지 않으며 `0x04`를 보내지도 않습니다. 필요한 변수가 빠져 있으면 실제 보드 테스트는 건너뛰고, 빠진 변수의 이름을 알려 줍니다.

```powershell
# PowerShell: Quartus 디렉터리와 --list-cables로 확인한 케이블 이름을 설정합니다
$env:JUART_RUN_HARDWARE = "1"
$env:JUART_HARDWARE_ROOT = "C:/altera/25.1std/qprogrammer"
$env:JUART_HARDWARE_CABLE = "USB-Blaster [USB-0]"
uv run pytest -q tests/test_hardware.py
# 끝나면 변수를 지웁니다
Remove-Item Env:JUART_RUN_HARDWARE
```

```bash
# Linux: Quartus 디렉터리와 --list-cables로 확인한 케이블 이름
JUART_RUN_HARDWARE=1 JUART_HARDWARE_ROOT=/opt/intelFPGA/quartus JUART_HARDWARE_CABLE='USB-Blaster [USB-0]' uv run pytest -q tests/test_hardware.py
```

```bash
# macOS: --list-cables로 확인한 케이블 식별자
JUART_RUN_HARDWARE=1 JUART_HARDWARE_CABLE='usbblaster:6001:1:2:-' uv run pytest -q tests/test_hardware.py
```

### 8.4 메모리 왕복 테스트

보드에는 번들 `echo_memory`처럼 JTAG UART와 쓰기 가능한 메모리 인스턴스가 있는 디자인이 미리 올라가 있어야 합니다. macOS에서는 Python에 Tcl이 있어야 합니다(§1.3).

```bash
# macOS
JUART_RUN_MACOS_MEMORY=1 JUART_MACOS_MEMORY_INSTANCE=DMEM uv run pytest -q tests/test_macos_memory_hardware.py
```

```bash
# Linux. Windows에서는 같은 변수를 $env:NAME = "value" 형식으로 설정합니다
JUART_RUN_QUARTUS_MEMORY=1 JUART_QUARTUS_MEMORY_INSTANCE=DMEM JUART_HARDWARE_ROOT=/opt/intelFPGA/quartus JUART_HARDWARE_CABLE='USB-Blaster [USB-0]' uv run pytest -q tests/test_quartus_memory_hardware.py
```

두 테스트 모두 인스턴스를 `.mif`와 `.hex` 파일로 읽어 내고, 내용을 반전한 값을 쓴 다음, 다시 읽어 비교합니다. 그런 뒤 원래 내용을 다시 써서 확인합니다. FPGA는 프로그래밍하지 않습니다.

---

## 9. 서드파티 고지

- **intel_jtag_uart**: macOS 드라이버 모듈 `_macos_usbblaster.py`, `_macos_jtag.py`, `_macos_atlantic.py`는 Tom Verbeure의 [intel_jtag_uart](https://github.com/tomverbeure/intel_jtag_uart)를 바탕으로 만들었으며 MIT License에 따라 사용합니다. 저작권 표시와 라이선스 전문은 각 파일에 들어 있습니다.
- **번들 FPGA 예제 소스**: UART 에코 소스와 RAM 래퍼는 제공자의 허락을 받아 재배포합니다. 원본 소스 주석과 `fpga/SOURCE_REFERENCES.txt`는 그대로 두었습니다. RAM 래퍼에는 Quartus 25.1에 맞춘 파라미터와 read-during-write 모드 조정이 들어 있습니다. 이 프로젝트에서 작성한 Tcl 예제, 빌드 설정, 타이밍 제약에는 MIT License가 적용됩니다. HDL은 Quartus가 제공하는 프리미티브를 인스턴스화하며, 그 구현과 벤더 라이브러리, 도구, 드라이버, 비트스트림은 이 패키지에 들어 있지 않습니다. HDL을 포함해도 된다는 허락이 Altera/Intel 소프트웨어나 IP에 대한 권리를 주는 것은 아닙니다. 전문은 [`src/juart/examples/NOTICE`](../src/juart/examples/NOTICE)에 있습니다.
- **juart-cli**: [MIT License](../LICENSE)로 공개합니다.

[English](https://github.com/snowykr/juart-cli/blob/main/README.md) | [日本語](https://github.com/snowykr/juart-cli/blob/main/README.ja.md) | [한국어](https://github.com/snowykr/juart-cli/blob/main/README.ko.md)

# juart-cli

`juart`는 Intel/Altera FPGA용 대화형 JTAG UART 터미널입니다. 인시스템 메모리를 읽고 쓰는 명령도 함께 제공합니다.

## 지원 플랫폼

| OS | 설치할 것 | 케이블과 드라이버 |
| --- | --- | --- |
| Windows x64 | Quartus 또는 단독 설치형 Quartus Programmer, 그리고 케이블의 OS 드라이버 | Quartus `jtagconfig`에 표시되는 케이블. `quartus` 드라이버 |
| Linux x64 | Quartus 또는 단독 설치형 Quartus Programmer. JTAG 서버가 케이블을 쓸 수 있는 권한도 필요합니다 | Quartus `jtagconfig`에 표시되는 케이블. `quartus` 드라이버 |
| macOS arm64 / x86_64 | Homebrew의 `libftdi`와 `libusb`. Quartus는 필요 없습니다 | USB-Blaster(USB ID `09fb:6001`~`09fb:6003`). 내장 `macos` 드라이버 |

어느 플랫폼이든 64비트 Python 3.12 이상과, JTAG UART가 들어 있는 디자인을 이미 올려 둔 FPGA가 필요합니다. 지원 구성과 테스트한 구성은 [사용자 가이드](https://github.com/snowykr/juart-cli/blob/main/docs/user-guide.ko.md) 7장에 정리되어 있습니다.

## 설치

```bash
uv tool install juart-cli
```

pip를 쓴다면 가상 환경 안에서 `python -m pip install juart-cli`를 실행합니다.

macOS에서는 라이브러리 두 개를 먼저 설치합니다. `macos` 드라이버는 0.3.0 이상 버전에 들어 있습니다.

```bash
brew install libftdi libusb
uv tool install "juart-cli>=0.3.0"
```

개발 중인 버전을 쓰려면 어느 플랫폼에서든 `uv tool install git+https://github.com/snowykr/juart-cli`로 저장소에서 설치합니다.

Homebrew가 아닌 곳에 있는 `libftdi`와 `libusb`를 쓰려면 `JUART_LIBFTDI`와 `JUART_LIBUSB`에 두 라이브러리 파일의 절대 경로를 지정합니다.

## 첫 세션

먼저 JTAG UART가 들어 있는 디자인을 보드에 올려 둡니다. 받은 바이트를 그대로 돌려주는 디자인은 아래 '번들 예제' 절에 있습니다.

Windows(PowerShell):

```powershell
# Quartus 도구가 PATH에 없을 때만 필요합니다
$env:QUARTUS_ROOTDIR = 'C:\altera_lite\25.1std\quartus'
juart --list-cables
juart
```

Linux:

```bash
# Quartus 도구가 PATH에 없을 때만 필요합니다
export QUARTUS_ROOTDIR=/opt/intelFPGA/quartus
juart --list-cables
juart
```

macOS:

```bash
juart --list-cables
juart
```

Windows와 Linux에서 `juart`는 `PATH`에 있는 `jtagconfig`나 `quartus_stp`를 통해 Quartus를 찾습니다. `QUARTUS_ROOTDIR`나 `--quartus-root`로 설치 디렉터리를 직접 지정할 수도 있으며, 지정한 값이 우선합니다.

`--list-cables`는 케이블 식별자를 한 줄에 하나씩 출력합니다. `juart`는 시작하면 `[juart] Type : to enter a command - :h shows help, :q quits.`와 `[juart] Load command macros with --macro-file PATH; :macro list shows them.`(`--macro-file`로 매크로를 1개 이상 불러왔으면 불러온 매크로 수)을 출력합니다. 케이블, FPGA, JTAG UART가 각각 하나뿐이면 바로 연결해서 `[juart] Connected: cable <cable>, device 1, instance 0.`을 출력하고, 상태 줄에 `[connected] [direct] [TRANSMIT] [pending 0 bytes] [log off] [view text]`가 표시됩니다. 여러 개라면 찾은 케이블이나 JTAG UART 목록을 보여 주므로, `--cable`, `--device`, `--instance`로 대상을 지정합니다.

| 입력 | 결과 |
| --- | --- |
| `a` | `juart`가 그 바이트를 바로 보냅니다. 에코 디자인이 같은 바이트를 돌려주고 `[RX] a`가 표시됩니다. |
| `:h` | 명령과 키 조작 요약을 출력합니다. |
| `:d` | JTAG UART를 해제하고, 상태 줄이 `[disconnected]`로 바뀝니다. `:c`로 다시 연결합니다. |
| `:q` | 연결을 끊고 종료합니다. |

## 명령

`:`을 누르면 명령 줄이 열립니다. `Tab`은 명령 이름, `:view`와 `:log`의 인수, `:macro`의 하위 명령과 매크로 이름을 완성하고, `Up`과 `Down`은 이전 명령을 불러오며, `Esc`는 취소합니다.

명령 입력과 붙여넣기는 비 ASCII 파일 이름과 매크로 인수를 포함한 출력 가능한 Unicode를 정규화 없이 받아들이며 붙여넣은 Tab도 허용합니다. CR, LF와 그 밖의 제어 문자는 거부합니다. `direct`와 `buffer` 모드의 UART 텍스트 입력은 출력 가능한 ASCII와 Tab을 받아들이고, `:hex`는 임의의 바이트 값을 보냅니다.

| 명령 | 동작 |
| --- | --- |
| `:c` / `:connect` | 선택한 JTAG UART에 연결합니다. |
| `:d` / `:disconnect` | JTAG UART를 해제합니다. `juart`는 열린 채로 있고, 보내지 않은 입력도 그대로 남습니다. |
| `:r` / `:reconnect` | 연결을 끊었다가 다시 연결합니다. |
| `:s` / `:status` | 연결 상태, 모드, 입력 컨텍스트, 대기 중인 바이트 수, 진행 상황, 표시 형식, 로그, 셸, 마지막 오류를 출력합니다. |
| `:i` / `:info` | 드라이버, 케이블, 디바이스, 인스턴스, 상태, 드라이버 세부 정보를 한 줄에 `key: value` 하나씩 출력합니다. |
| `:h` / `:help` | 명령과 키 조작 요약을 출력합니다. |
| `:q` / `:quit` | 연결을 끊고 종료합니다. `Ctrl+C`도 같은 동작이지만, 메모리 명령이나 매크로가 실행 중일 때는 취소를 요청합니다. |
| `:direct` | 키를 누를 때마다 바로 보냅니다(시작할 때의 모드). `Enter`는 `0x0D`, `Tab`은 `0x09`, `Backspace`는 `0x08`, `Ctrl+D`는 `0x04`를 보냅니다. |
| `:buffer` | 최대 4096바이트의 한 줄을 편집합니다. `Enter`는 편집한 바이트만 보내며 CR이나 LF를 붙이지 않습니다. |
| `:hex <pairs>` | 두 자리 16진수로 적은 1~4096바이트를 보냅니다. 예: `:hex 61 62 0d` |
| `:view text\|hex` | 받은 바이트를 텍스트로 볼지 16진수로 볼지 고릅니다. |
| `:mset <instance> <file>` / `:memset` | `.mif` 또는 `.hex` 파일을 메모리 인스턴스에 씁니다. `:memeset`도 쓸 수 있습니다. |
| `:mget <instance> <file>` / `:memget` | 메모리 인스턴스를 새 `.mif` 또는 `.hex` 파일로 읽어 냅니다. |
| `:log start <path>`, `:log stop` | 세션을 새 JSONL 파일에 기록합니다. `:log stop`으로 기록을 멈춥니다. |
| `:macro list`, `:macro show <name>`, `:macro run <name> [arg ...]` | 불러온 매크로 목록이나 정의를 보거나, 인수를 전달해 실행합니다. |
| `:! [command]` | 연결을 끊은 상태에서 셸 명령을 실행하거나 셸을 엽니다. |
| `::` | `:` 문자 자체를 보냅니다(`buffer` 모드에서는 입력란에 넣습니다). |

## 메모리 읽기와 쓰기

```text
:mget DMEM before.mif
:mset DMEM update.mif
```

`DMEM`은 번들 `echo_memory` 디자인에 들어 있는 256워드, 32비트 메모리 인스턴스입니다. `:mget`은 인스턴스를 새 파일로 읽어 내며, 이미 있는 파일은 거부합니다. `:mset`은 파일을 인스턴스에 씁니다. 전송하는 동안 `juart`는 JTAG UART를 해제했다가 끝나면 다시 연결합니다. Windows와 Linux에서는 Quartus의 `quartus_stp`가 전송을 수행하고, macOS에서는 드라이버가 직접 수행합니다. 메모리 명령은 세션의 케이블을 쓰며, FPGA는 그 케이블 체인에 있는 유일한 디바이스여야 합니다. 케이블이 정해지지 않은 세션에서는 연결된 케이블이 정확히 하나여야 합니다. 전송 한 번에 쓸 수 있는 시간은 최대 120초이고, `--memory-timeout`으로 바꿀 수 있습니다. 파일 규칙과 한도는 [사용자 가이드](https://github.com/snowykr/juart-cli/blob/main/docs/user-guide.ko.md) 5.4절에 있습니다.

## 명령 매크로

명령 매크로와 Unicode 명령 입력은 0.4.0 이상 버전에 들어 있습니다.

이름을 붙인 매크로는 `:hex`, `:mset`, `:mget`을 포함한 기존 명령을 매개변수와 함께 한 단계씩 순서대로 실행합니다. `juart --macro-file macros.toml`로 TOML 파일을 지정하면 `juart`는 연결하기 전에 한 번만 불러와 검증하며, `:macro run`을 실행할 때만 매크로를 실행합니다. 단계의 인수는 문자열 리터럴이나 인수 전체를 대체하는 매개변수 참조이며, `:!`, `:quit`, 중첩된 `:macro` 단계는 사용할 수 없습니다.

단계가 실패하면 매크로 실행을 멈추며, 이미 끝난 단계의 효과는 그대로 남습니다. 실행 중인 매크로는 `Ctrl+C`로 취소할 수 있습니다. 실행 중인 메모리 전송은 취소되고, 그 밖의 실행 중인 단계는 현재 작업을 마친 뒤 다음 단계로 넘어가지 않습니다. TOML 스키마와 예제는 [사용자 가이드](https://github.com/snowykr/juart-cli/blob/main/docs/user-guide.ko.md) 5.5절에 있습니다.

## 셸 전환과 로그

```text
:d
:! quartus_pgm -c "USB-Blaster [USB-0]" -m JTAG -o "p;design.sof"
:c
```

`:!`는 `juart`가 연결을 끊은 상태에서 셸에서 명령을 실행하므로, 그사이 다른 도구가 케이블을 쓸 수 있습니다. 보내지 않은 입력은 그대로 남고, `:c`로 세션을 이어 갑니다.

```text
:log start run-01.jsonl
:log stop
```

로그에는 보낸 바이트, 받은 바이트, 연결 상태 변화가 한 줄에 JSON 레코드 하나씩 남습니다. `:log start`는 새 파일을 만들고 `Logging to <absolute path>.`를 출력하며, 이미 있는 파일은 거부합니다.

## 번들 예제

```bash
juart --copy-examples juart-examples
cd juart-examples/fpga
quartus_sh -t build.tcl echo
quartus_pgm -c "USB-Blaster [USB-0]" -m JTAG -o "p;build/echo/output_files/echo.sof"
```

`--copy-examples`는 FPGA 디자인 두 개와 메모리용 스크립트를 새 디렉터리에 복사합니다. `echo`는 받은 바이트를 모두 그대로 돌려줍니다. `echo_memory`는 여기에 `DMEM` 메모리 인스턴스를 더한 것으로, `build.tcl echo_memory`로 빌드합니다. 둘 다 DE0-CV 보드(Cyclone V 5CEBA4F23C7)용이며, 빌드하려면 Cyclone V를 지원하는 Quartus가 필요합니다. 빌드 결과는 `build/<design>/output_files/<design>.sof`에 생깁니다.

`juart`는 FPGA를 프로그래밍하지 않습니다. `.sof`는 Windows나 Linux의 Quartus Programmer(`quartus_pgm`)로 올리며, 올린 디자인은 보드 전원이 꺼질 때까지 유지됩니다. USB를 뽑을 때 보드 전원도 꺼진다면 디자인을 다시 올린 뒤 `:connect`를 실행합니다. 두 디자인 모두 바이트 `0x04`(`direct` 모드의 `Ctrl+D`)를 받으면 `KEY[1]`을 누를 때까지 에코를 멈춥니다.

## 옵션

| 옵션 | 설명 |
| --- | --- |
| `--list-cables` | 드라이버가 찾은 케이블을 한 줄에 하나씩 출력하고 종료합니다. |
| `--list-drivers` | 드라이버마다 필요한 파일이 있는지 출력하고 종료합니다. |
| `--cable CABLE` | 케이블 식별자. `--list-cables`가 출력한 그대로 적습니다. |
| `--device DEVICE` | JTAG 체인에서 FPGA의 위치. 1부터 셉니다. 기본값은 JTAG UART가 있는 유일한 디바이스입니다. |
| `--instance INSTANCE` | JTAG UART 인스턴스 번호. 0~255. 기본값은 유일한 인스턴스입니다. |
| `--driver {auto,quartus,macos}` | 드라이버. 기본값 `auto`는 macOS에서 `macos`, Windows와 Linux에서 `quartus`를 고릅니다. |
| `--quartus-root QUARTUS_ROOT` | Windows와 Linux의 Quartus 설치 디렉터리. `QUARTUS_ROOTDIR`보다 우선합니다. 둘 다 없으면 `PATH`에 있는 `jtagconfig`나 `quartus_stp`를 통해 설치 디렉터리를 찾습니다. |
| `--shell SHELL` | `:!`에 쓸 셸. 기본값은 Windows에서 `COMSPEC`, 그 밖에서는 `SHELL`입니다. Windows에서는 `cmd`, PowerShell, POSIX 셸을, macOS와 Linux에서는 어떤 셸이든 지정할 수 있습니다. |
| `--hdl-dir HDL_DIR` | 직접 만든 `memset.tcl`과 `memget.tcl`이 있는 디렉터리. 기본값은 번들 스크립트입니다. |
| `--macro-file PATH` | 연결 전에 이 TOML 파일에서 명령 매크로를 한 번 불러옵니다. `--list-cables`, `--list-drivers`, `--copy-examples`와 함께 쓸 수 없습니다. |
| `--connect-timeout SECONDS` | 연결과 `--list-cables`의 제한 시간. 0.1~60. 기본값은 3입니다. |
| `--write-timeout SECONDS` | 전송할 때 JTAG UART가 데이터를 받아들이기를 기다리는 제한 시간. 0.1~60. 기본값은 2입니다. 제한 시간에 도달하면 전송을 멈추고 UART 연결을 끊습니다. |
| `--memory-timeout SECONDS` | `:mset` 또는 `:mget` 한 번의 제한 시간. 0.1~3600. 기본값은 120입니다. |
| `--copy-examples DIRECTORY` | 번들 스크립트와 FPGA 소스를 새 디렉터리에 복사하고 종료합니다. |
| `--version`, `--help` | 버전 또는 옵션 요약을 출력하고 종료합니다. |

`juart`는 드라이버 쓰기 한 번에 최대 256바이트를 보냅니다. 드라이버 쓰기가 1바이트 이상 받아들이고 돌아오면 `juart`는 남은 바이트에 대해 `--write-timeout`을 다시 잽니다. 받아들인 바이트가 0이거나 수신 데이터만 있을 때는 제한 시간이 그대로 흐릅니다. macOS에서는 1바이트 이상 받아들이는 즉시 쓰기가 돌아오지만, `quartus` 드라이버는 받아들인 바이트를 플러시한 뒤 돌아오므로 플러시 시간도 현재 제한 시간에 포함됩니다.

## 문서

- 사용자 가이드: [English](https://github.com/snowykr/juart-cli/blob/main/docs/user-guide.en.md) | [日本語](https://github.com/snowykr/juart-cli/blob/main/docs/user-guide.ja.md) | [한국어](https://github.com/snowykr/juart-cli/blob/main/docs/user-guide.ko.md)
- 릴리스별 변경 사항: [CHANGELOG.md](https://github.com/snowykr/juart-cli/blob/main/CHANGELOG.md)
- 메인테이너용 릴리스 절차: [RELEASING.md](https://github.com/snowykr/juart-cli/blob/main/RELEASING.md)

## 개발

```bash
uv sync
uv run ruff check src tests
uv run pytest
```

테스트 스위트와, 따로 켜야 실행되는 하드웨어 테스트는 사용자 가이드 8장에서 설명합니다.

## 서드파티 고지

- macOS 드라이버 모듈 `_macos_usbblaster.py`, `_macos_jtag.py`, `_macos_atlantic.py`는 Tom Verbeure의 [intel_jtag_uart](https://github.com/tomverbeure/intel_jtag_uart)를 바탕으로 만들었으며 MIT License에 따라 사용합니다. 저작권 표시와 라이선스 전문은 각 파일에 들어 있습니다.
- 번들된 UART 에코 소스와 RAM 래퍼는 제공자의 허락을 받아 재배포합니다. 고지 전문은 [`src/juart/examples/NOTICE`](https://github.com/snowykr/juart-cli/blob/main/src/juart/examples/NOTICE)에 있습니다.
- `juart-cli` 자체는 [MIT License](https://github.com/snowykr/juart-cli/blob/main/LICENSE)로 공개합니다.

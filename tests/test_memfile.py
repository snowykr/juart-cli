from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

from juart import _memfile
from juart._memfile import MemoryFileError, parse, serialize

# Words read back by Quartus 25.1 from a real 32x256 RAM (``pattern readback.mif``);
# the same words Quartus read back after writing ``pattern.hex`` (``hex roundtrip.mif``).
PATTERN_BLOB = (
    "A55A00FFA45804F7A75E08EFA65C0CE7A15210DFA05014D7A35618CFA2541CC7"
    "AD4A20BFAC4824B7AF4E28AFAE4C2CA7A942309FA8403497AB46388FAA443C87"
    "B57A407FB4784477B77E486FB67C4C67B172505FB0705457B376584FB2745C47"
    "BD6A603FBC686437BF6E682FBE6C6C27B962701FB8607417BB66780FBA647C07"
    "851A81FF841885F7871E89EF861C8DE7811291DF801095D7831699CF82149DC7"
    "8D0AA1BF8C08A5B78F0EA9AF8E0CADA78902B19F8800B5978B06B98F8A04BD87"
    "953AC17F9438C577973EC96F963CCD679132D15F9030D5579336D94F9234DD47"
    "9D2AE13F9C28E5379F2EE92F9E2CED279922F11F9820F5179B26F90F9A24FD07"
    "E5DB02FFE4D906F7E7DF0AEFE6DD0EE7E1D312DFE0D116D7E3D71ACFE2D51EC7"
    "EDCB22BFECC926B7EFCF2AAFEECD2EA7E9C3329FE8C13697EBC73A8FEAC53E87"
    "F5FB427FF4F94677F7FF4A6FF6FD4E67F1F3525FF0F15657F3F75A4FF2F55E47"
    "FDEB623FFCE96637FFEF6A2FFEED6E27F9E3721FF8E17617FBE77A0FFAE57E07"
    "C59B83FFC49987F7C79F8BEFC69D8FE7C19393DFC09197D7C3979BCFC2959FC7"
    "CD8BA3BFCC89A7B7CF8FABAFCE8DAFA7C983B39FC881B797CB87BB8FCA85BF87"
    "D5BBC37FD4B9C777D7BFCB6FD6BDCF67D1B3D35FD0B1D757D3B7DB4FD2B5DF47"
    "DDABE33FDCA9E737DFAFEB2FDEADEF27D9A3F31FD8A1F717DBA7FB0FDAA5FF07"
    "245804FF275E08F7265C0CEF215210E7205014DF235618D722541CCF2D4A20C7"
    "2C4824BF2F4E28B72E4C2CAF294230A72840349F2B4638972A443C8F357A4087"
    "3478447F377E4877367C4C6F317250673070545F3376585732745C4F3D6A6047"
    "3C68643F3F6E68373E6C6C2F396270273860741F3B6678173A647C0F051A8007"
    "041885FF071E89F7061C8DEF011291E7001095DF031699D702149DCF0D0AA1C7"
    "0C08A5BF0F0EA9B70E0CADAF0902B1A70800B59F0B06B9970A04BD8F153AC187"
    "1438C57F173EC977163CCD6F1132D1671030D55F1336D9571234DD4F1D2AE147"
    "1C28E53F1F2EE9371E2CED2F1922F1271820F51F1B26F9171A24FD0F65DB0107"
    "64D906FF67DF0AF766DD0EEF61D312E760D116DF63D71AD762D51ECF6DCB22C7"
    "6CC926BF6FCF2AB76ECD2EAF69C332A768C1369F6BC73A976AC53E8F75FB4287"
    "74F9467F77FF4A7776FD4E6F71F3526770F1565F73F75A5772F55E4F7DEB6247"
    "7CE9663F7FEF6A377EED6E2F79E3722778E1761F7BE77A177AE57E0F459B8207"
    "449987FF479F8BF7469D8FEF419393E7409197DF43979BD742959FCF4D8BA3C7"
    "4C89A7BF4F8FABB74E8DAFAF4983B3A74881B79F4B87BB974A85BF8F55BBC387"
    "54B9C77F57BFCB7756BDCF6F51B3D36750B1D75F53B7DB5752B5DF4F5DABE347"
    "5CA9E73F5FAFEB375EADEF2F59A3F32758A1F71F5BA7FB175AA5FF0FA4580307"
)
PATTERN = [int(PATTERN_BLOB[i : i + 8], 16) for i in range(0, len(PATTERN_BLOB), 8)]

# SHA-256 of the real Quartus dump from the "WIDTH=32;" line to the end (the Altera
# copyright block and the "Quartus Prime generated" comment line are excluded).
QUARTUS_PATTERN_BODY_SHA256 = "79cee75cc895ff3edc16f87b7d4060f011f593d520b6f7b5ca984aa078248dd7"
QUARTUS_ZERO_BODY_SHA256 = "91b240c4d1e970c16fadf84f222e5651fc6f3873e14fb8b383cbc67e783316d1"
PATTERN_HEX_SHA256 = "b7e0bacf36f0436738504fdc50b7a41030c1ce864f898bf9c3d80b658de44830"
PATTERN_INPUT_MIF_SHA256 = "503f6c6ef938c9ba3033fa571cb10586626220a3005d3273cf40698ddb9212ed"

# Optional directory of the original Quartus dump files (not distributed: they carry
# Altera's copyright header). The hashes above keep the comparison in every run.
GOLDEN_DIR = Path(os.environ.get("JUART_MEMORY_GOLDENS", "/nonexistent-juart-goldens"))

# Verbatim ``pattern.hex`` (CRLF in the original file); Quartus accepted it and read
# back exactly PATTERN.
PATTERN_HEX = (
    (
        ":04000000A55A00FFFE\n"
        ":04000100A45804F704\n"
        ":04000200A75E08EFFE\n"
        ":04000300A65C0CE704\n"
        ":04000400A15210DF16\n"
        ":04000500A05014D71C\n"
        ":04000600A35618CF16\n"
        ":04000700A2541CC71C\n"
        ":04000800AD4A20BF1E\n"
        ":04000900AC4824B724\n"
        ":04000A00AF4E28AF1E\n"
        ":04000B00AE4C2CA724\n"
        ":04000C00A942309F36\n"
        ":04000D00A84034973C\n"
        ":04000E00AB46388F36\n"
        ":04000F00AA443C873C\n"
        ":04001000B57A407FFE\n"
        ":04001100B478447704\n"
        ":04001200B77E486FFE\n"
        ":04001300B67C4C6704\n"
        ":04001400B172505F16\n"
        ":04001500B07054571C\n"
        ":04001600B376584F16\n"
        ":04001700B2745C471C\n"
        ":04001800BD6A603F1E\n"
        ":04001900BC68643724\n"
        ":04001A00BF6E682F1E\n"
        ":04001B00BE6C6C2724\n"
        ":04001C00B962701F36\n"
        ":04001D00B86074173C\n"
        ":04001E00BB66780F36\n"
        ":04001F00BA647C073C\n"
        ":04002000851A81FFBD\n"
        ":04002100841885F7C3\n"
        ":04002200871E89EFBD\n"
        ":04002300861C8DE7C3\n"
        ":04002400811291DFD5\n"
        ":04002500801095D7DB\n"
        ":04002600831699CFD5\n"
        ":0400270082149DC7DB\n"
        ":040028008D0AA1BFDD\n"
        ":040029008C08A5B7E3\n"
        ":04002A008F0EA9AFDD\n"
        ":04002B008E0CADA7E3\n"
        ":04002C008902B19FF5\n"
        ":04002D008800B597FB\n"
        ":04002E008B06B98FF5\n"
        ":04002F008A04BD87FB\n"
        ":04003000953AC17FBD\n"
        ":040031009438C577C3\n"
        ":04003200973EC96FBD\n"
        ":04003300963CCD67C3\n"
        ":040034009132D15FD5\n"
        ":040035009030D557DB\n"
        ":040036009336D94FD5\n"
        ":040037009234DD47DB\n"
        ":040038009D2AE13FDD\n"
        ":040039009C28E537E3\n"
        ":04003A009F2EE92FDD\n"
        ":04003B009E2CED27E3\n"
        ":04003C009922F11FF5\n"
        ":04003D009820F517FB\n"
        ":04003E009B26F90FF5\n"
        ":04003F009A24FD07FB\n"
        ":04004000E5DB02FFFB\n"
        ":04004100E4D906F701\n"
        ":04004200E7DF0AEFFB\n"
        ":04004300E6DD0EE701\n"
        ":04004400E1D312DF13\n"
        ":04004500E0D116D719\n"
        ":04004600E3D71ACF13\n"
        ":04004700E2D51EC719\n"
        ":04004800EDCB22BF1B\n"
        ":04004900ECC926B721\n"
        ":04004A00EFCF2AAF1B\n"
        ":04004B00EECD2EA721\n"
        ":04004C00E9C3329F33\n"
        ":04004D00E8C1369739\n"
        ":04004E00EBC73A8F33\n"
        ":04004F00EAC53E8739\n"
        ":04005000F5FB427FFB\n"
        ":04005100F4F9467701\n"
        ":04005200F7FF4A6FFB\n"
        ":04005300F6FD4E6701\n"
        ":04005400F1F3525F13\n"
        ":04005500F0F1565719\n"
        ":04005600F3F75A4F13\n"
        ":04005700F2F55E4719\n"
        ":04005800FDEB623F1B\n"
        ":04005900FCE9663721\n"
        ":04005A00FFEF6A2F1B\n"
        ":04005B00FEED6E2721\n"
        ":04005C00F9E3721F33\n"
        ":04005D00F8E1761739\n"
        ":04005E00FBE77A0F33\n"
        ":04005F00FAE57E0739\n"
        ":04006000C59B83FFBA\n"
        ":04006100C49987F7C0\n"
        ":04006200C79F8BEFBA\n"
        ":04006300C69D8FE7C0\n"
        ":04006400C19393DFD2\n"
        ":04006500C09197D7D8\n"
        ":04006600C3979BCFD2\n"
        ":04006700C2959FC7D8\n"
        ":04006800CD8BA3BFDA\n"
        ":04006900CC89A7B7E0\n"
        ":04006A00CF8FABAFDA\n"
        ":04006B00CE8DAFA7E0\n"
        ":04006C00C983B39FF2\n"
        ":04006D00C881B797F8\n"
        ":04006E00CB87BB8FF2\n"
        ":04006F00CA85BF87F8\n"
        ":04007000D5BBC37FBA\n"
        ":04007100D4B9C777C0\n"
        ":04007200D7BFCB6FBA\n"
        ":04007300D6BDCF67C0\n"
        ":04007400D1B3D35FD2\n"
        ":04007500D0B1D757D8\n"
        ":04007600D3B7DB4FD2\n"
        ":04007700D2B5DF47D8\n"
        ":04007800DDABE33FDA\n"
        ":04007900DCA9E737E0\n"
        ":04007A00DFAFEB2FDA\n"
        ":04007B00DEADEF27E0\n"
        ":04007C00D9A3F31FF2\n"
        ":04007D00D8A1F717F8\n"
        ":04007E00DBA7FB0FF2\n"
        ":04007F00DAA5FF07F8\n"
        ":04008000245804FFFD\n"
        ":04008100275E08F7F7\n"
        ":04008200265C0CEFFD\n"
        ":04008300215210E70F\n"
        ":04008400205014DF15\n"
        ":04008500235618D70F\n"
        ":0400860022541CCF15\n"
        ":040087002D4A20C717\n"
        ":040088002C4824BF1D\n"
        ":040089002F4E28B717\n"
        ":04008A002E4C2CAF1D\n"
        ":04008B00294230A72F\n"
        ":04008C002840349F35\n"
        ":04008D002B4638972F\n"
        ":04008E002A443C8F35\n"
        ":04008F00357A4087F7\n"
        ":040090003478447FFD\n"
        ":04009100377E4877F7\n"
        ":04009200367C4C6FFD\n"
        ":04009300317250670F\n"
        ":040094003070545F15\n"
        ":04009500337658570F\n"
        ":0400960032745C4F15\n"
        ":040097003D6A604717\n"
        ":040098003C68643F1D\n"
        ":040099003F6E683717\n"
        ":04009A003E6C6C2F1D\n"
        ":04009B00396270272F\n"
        ":04009C003860741F35\n"
        ":04009D003B6678172F\n"
        ":04009E003A647C0F35\n"
        ":04009F00051A8007B7\n"
        ":0400A000041885FFBC\n"
        ":0400A100071E89F7B6\n"
        ":0400A200061C8DEFBC\n"
        ":0400A300011291E7CE\n"
        ":0400A400001095DFD4\n"
        ":0400A500031699D7CE\n"
        ":0400A60002149DCFD4\n"
        ":0400A7000D0AA1C7D6\n"
        ":0400A8000C08A5BFDC\n"
        ":0400A9000F0EA9B7D6\n"
        ":0400AA000E0CADAFDC\n"
        ":0400AB000902B1A7EE\n"
        ":0400AC000800B59FF4\n"
        ":0400AD000B06B997EE\n"
        ":0400AE000A04BD8FF4\n"
        ":0400AF00153AC187B6\n"
        ":0400B0001438C57FBC\n"
        ":0400B100173EC977B6\n"
        ":0400B200163CCD6FBC\n"
        ":0400B3001132D167CE\n"
        ":0400B4001030D55FD4\n"
        ":0400B5001336D957CE\n"
        ":0400B6001234DD4FD4\n"
        ":0400B7001D2AE147D6\n"
        ":0400B8001C28E53FDC\n"
        ":0400B9001F2EE937D6\n"
        ":0400BA001E2CED2FDC\n"
        ":0400BB001922F127EE\n"
        ":0400BC001820F51FF4\n"
        ":0400BD001B26F917EE\n"
        ":0400BE001A24FD0FF4\n"
        ":0400BF0065DB0107F5\n"
        ":0400C00064D906FFFA\n"
        ":0400C10067DF0AF7F4\n"
        ":0400C20066DD0EEFFA\n"
        ":0400C30061D312E70C\n"
        ":0400C40060D116DF12\n"
        ":0400C50063D71AD70C\n"
        ":0400C60062D51ECF12\n"
        ":0400C7006DCB22C714\n"
        ":0400C8006CC926BF1A\n"
        ":0400C9006FCF2AB714\n"
        ":0400CA006ECD2EAF1A\n"
        ":0400CB0069C332A72C\n"
        ":0400CC0068C1369F32\n"
        ":0400CD006BC73A972C\n"
        ":0400CE006AC53E8F32\n"
        ":0400CF0075FB4287F4\n"
        ":0400D00074F9467FFA\n"
        ":0400D10077FF4A77F4\n"
        ":0400D20076FD4E6FFA\n"
        ":0400D30071F352670C\n"
        ":0400D40070F1565F12\n"
        ":0400D50073F75A570C\n"
        ":0400D60072F55E4F12\n"
        ":0400D7007DEB624714\n"
        ":0400D8007CE9663F1A\n"
        ":0400D9007FEF6A3714\n"
        ":0400DA007EED6E2F1A\n"
        ":0400DB0079E372272C\n"
        ":0400DC0078E1761F32\n"
        ":0400DD007BE77A172C\n"
        ":0400DE007AE57E0F32\n"
        ":0400DF00459B8207B4\n"
        ":0400E000449987FFB9\n"
        ":0400E100479F8BF7B3\n"
        ":0400E200469D8FEFB9\n"
        ":0400E300419393E7CB\n"
        ":0400E400409197DFD1\n"
        ":0400E50043979BD7CB\n"
        ":0400E60042959FCFD1\n"
        ":0400E7004D8BA3C7D3\n"
        ":0400E8004C89A7BFD9\n"
        ":0400E9004F8FABB7D3\n"
        ":0400EA004E8DAFAFD9\n"
        ":0400EB004983B3A7EB\n"
        ":0400EC004881B79FF1\n"
        ":0400ED004B87BB97EB\n"
        ":0400EE004A85BF8FF1\n"
        ":0400EF0055BBC387B3\n"
        ":0400F00054B9C77FB9\n"
        ":0400F10057BFCB77B3\n"
        ":0400F20056BDCF6FB9\n"
        ":0400F30051B3D367CB\n"
        ":0400F40050B1D75FD1\n"
        ":0400F50053B7DB57CB\n"
        ":0400F60052B5DF4FD1\n"
        ":0400F7005DABE347D3\n"
        ":0400F8005CA9E73FD9\n"
        ":0400F9005FAFEB37D3\n"
        ":0400FA005EADEF2FD9\n"
        ":0400FB0059A3F327EB\n"
        ":0400FC0058A1F71FF1\n"
        ":0400FD005BA7FB17EB\n"
        ":0400FE005AA5FF0FF1\n"
        ":0400FF00A4580307F7\n"
        ":00000001FF\n"
    )
    .replace("\n", "\r\n")
    .encode("ascii")
)

DUMP_PREFIX = b"-- juart memory dump\r\n\r\n"

# Asymmetric words at non-palindromic addresses: byte/word reversal and byte-addressing
# bugs all change the encoded files.
ASYM_WORDS = [0, 0x01234567, 0x89ABCDEF, 0, 0, 0x80000001, 0x00FF0102, 0]
ASYM_HEX = (
    b":0400000000000000FC\r\n"
    b":04000100012345672B\r\n"
    b":0400020089ABCDEF0A\r\n"
    b":0400030000000000F9\r\n"
    b":0400040000000000F8\r\n"
    b":040005008000000176\r\n"
    b":0400060000FF0102F4\r\n"
    b":0400070000000000F5\r\n"
    b":00000001FF\r\n"
)
ASYM_MIF = (
    b"-- juart memory dump\r\n"
    b"\r\n"
    b"WIDTH=32;\r\n"
    b"DEPTH=8;\r\n"
    b"\r\n"
    b"ADDRESS_RADIX=HEX;\r\n"
    b"DATA_RADIX=BIN;\r\n"
    b"\r\n"
    b"CONTENT BEGIN\r\n"
    b"\t0  :   00000000000000000000000000000000;\r\n"
    b"\t1  :   00000001001000110100010101100111;\r\n"
    b"\t2  :   10001001101010111100110111101111;\r\n"
    b"\t[3..4]  :   00000000000000000000000000000000;\r\n"
    b"\t5  :   10000000000000000000000000000001;\r\n"
    b"\t6  :   00000000111111110000000100000010;\r\n"
    b"\t7  :   00000000000000000000000000000000;\r\n"
    b"END;\r\n"
)

BOUNDARY_WIDTHS = [1, 2, 7, 8, 9, 31, 32, 33, 40, 64]


def mif(body: str, width: int = 32, depth: int = 8, radix: str = "HEX") -> bytes:
    return (
        f"WIDTH={width};\nDEPTH={depth};\nADDRESS_RADIX=HEX;\nDATA_RADIX={radix};\n"
        f"CONTENT BEGIN\n{body}\nEND;\n"
    ).encode("ascii")


def hex_record(record_type: int, offset: int, body: bytes) -> bytes:
    payload = bytes((len(body), offset >> 8, offset & 0xFF, record_type)) + body
    return b":" + payload.hex().upper().encode() + b"%02X" % (-sum(payload) & 0xFF)


def mif_error(text: bytes, match: str, width: int = 32, depth: int = 8) -> None:
    with pytest.raises(MemoryFileError, match=match):
        parse(text, ".mif", width, depth)


def hex_error(text: bytes, match: str, width: int = 32, depth: int = 8) -> None:
    with pytest.raises(MemoryFileError, match=match):
        parse(text, ".hex", width, depth)


def quartus_style_body(words: list[int]) -> bytes:
    """Rebuild the Quartus dump body independently of the module (checked by hash)."""
    lines = ["WIDTH=32;", "DEPTH=256;", "", "ADDRESS_RADIX=HEX;", "DATA_RADIX=BIN;", ""]
    lines.append("CONTENT BEGIN")
    lines += [f"\t{address:03X}  :   {word:032b};" for address, word in enumerate(words)]
    lines.append("END;")
    return ("\r\n".join(lines) + "\r\n").encode("ascii")


# ----------------------------------------------------------------------- goldens


def test_pattern_literals_are_pinned() -> None:
    assert len(PATTERN) == 256
    assert PATTERN[0] == 0xA55A00FF
    assert PATTERN[1] == 0xA45804F7
    assert PATTERN[0xFE] == 0x5AA5FF0F
    assert PATTERN[0xFF] == 0xA4580307
    assert hashlib.sha256(PATTERN_HEX).hexdigest() == PATTERN_HEX_SHA256
    assert PATTERN_HEX.startswith(b":04000000A55A00FFFE\r\n:04000100A45804F704\r\n")
    assert PATTERN_HEX.endswith(b":0400FE005AA5FF0FF1\r\n:0400FF00A4580307F7\r\n:00000001FF\r\n")


def test_quartus_readback_body_parses_to_pattern() -> None:
    body = quartus_style_body(PATTERN)
    assert hashlib.sha256(body).hexdigest() == QUARTUS_PATTERN_BODY_SHA256
    assert parse(body, ".mif", 32, 256) == PATTERN


def test_quartus_pattern_hex_parses_to_quartus_readback() -> None:
    # Independent Quartus oracle: Quartus wrote pattern.hex to RAM and read back PATTERN.
    assert parse(PATTERN_HEX, ".hex", 32, 256) == PATTERN


def test_pattern_input_mif_parses_to_pattern() -> None:
    lines = ["WIDTH=32;", "DEPTH=256;", "ADDRESS_RADIX=HEX;", "DATA_RADIX=HEX;", "CONTENT BEGIN"]
    lines += [f"{address:02X} : {word:08X};" for address, word in enumerate(PATTERN)]
    lines.append("END;")
    data = ("\r\n".join(lines) + "\r\n").encode("ascii")
    assert hashlib.sha256(data).hexdigest() == PATTERN_INPUT_MIF_SHA256
    assert parse(data, ".mif", 32, 256) == PATTERN


def test_serialize_mif_matches_quartus_dump_layout() -> None:
    data = serialize(PATTERN, ".mif", 32)
    assert data.startswith(DUMP_PREFIX)
    assert hashlib.sha256(data[len(DUMP_PREFIX) :]).hexdigest() == QUARTUS_PATTERN_BODY_SHA256
    assert b"\tCONTENT" not in data
    assert data.split(b"\r\n")[9] == b"\t000  :   10100101010110100000000011111111;"
    assert data.endswith(b"\t0FF  :   10100100010110000000001100000111;\r\nEND;\r\n")
    assert b"\n" not in data.replace(b"\r\n", b"")
    assert b"Altera" not in data and b"Copyright" not in data and b"Quartus" not in data


def test_serialize_all_zero_mif_matches_quartus_dump() -> None:
    expected_body = (
        b"WIDTH=32;\r\nDEPTH=256;\r\n\r\nADDRESS_RADIX=HEX;\r\nDATA_RADIX=BIN;\r\n\r\n"
        b"CONTENT BEGIN\r\n\t[000..0FF]  :   00000000000000000000000000000000;\r\nEND;\r\n"
    )
    assert hashlib.sha256(expected_body).hexdigest() == QUARTUS_ZERO_BODY_SHA256
    assert serialize([0] * 256, ".mif", 32) == DUMP_PREFIX + expected_body
    assert parse(expected_body, ".mif", 32, 256) == [0] * 256


def test_serialize_hex_matches_pattern_hex() -> None:
    assert serialize(PATTERN, ".hex", 32) == PATTERN_HEX


@pytest.mark.skipif(
    not GOLDEN_DIR.is_dir(), reason="set JUART_MEMORY_GOLDENS to the Quartus dump directory"
)
def test_real_quartus_golden_files() -> None:
    readback = (GOLDEN_DIR / "pattern readback.mif").read_bytes()
    roundtrip = (GOLDEN_DIR / "hex roundtrip.mif").read_bytes()
    pattern_hex = (GOLDEN_DIR / "pattern.hex").read_bytes()
    assert parse(readback, ".mif", 32, 256) == PATTERN
    assert parse(roundtrip, ".mif", 32, 256) == parse(pattern_hex, ".hex", 32, 256) == PATTERN
    assert parse((GOLDEN_DIR / "pattern input.mif").read_bytes(), ".mif", 32, 256) == PATTERN
    for name in ("disconnected.mif", "restored.mif"):
        dump = (GOLDEN_DIR / name).read_bytes()
        assert parse(dump, ".mif", 32, 256) == [0] * 256
        assert serialize([0] * 256, ".mif", 32)[len(DUMP_PREFIX) :] == dump[dump.index(b"WIDTH=") :]
    assert (
        serialize(PATTERN, ".mif", 32)[len(DUMP_PREFIX) :] == readback[readback.index(b"WIDTH=") :]
    )
    assert serialize(PATTERN, ".hex", 32) == pattern_hex


# --------------------------------------------------- asymmetric word/byte order


def test_asymmetric_words_serialize_to_literal_hex() -> None:
    assert serialize(ASYM_WORDS, ".hex", 32) == ASYM_HEX


def test_asymmetric_words_serialize_to_literal_mif() -> None:
    assert serialize(ASYM_WORDS, ".mif", 32) == ASYM_MIF


def test_asymmetric_literal_hex_parses_to_words() -> None:
    assert parse(ASYM_HEX, ".hex", 32, 8) == ASYM_WORDS


def test_asymmetric_literal_mif_parses_to_words() -> None:
    assert parse(ASYM_MIF, ".mif", 32, 8) == ASYM_WORDS
    text = mif("1 : 01234567;\n2 : 89ABCDEF;\n5 : 80000001 00FF0102;")
    assert parse(text, ".mif", 32, 8) == ASYM_WORDS


def test_hex_address_field_is_word_address_not_byte_address() -> None:
    # A byte-addressed reader would place this word at address 1 (4 bytes / 4).
    data = b":0400040001020304EE\r\n:00000001FF\r\n"
    assert parse(data, ".hex", 32, 8) == [0, 0, 0, 0, 0x01020304, 0, 0, 0]
    assert parse(b":0400000001020304F2\r\n:00000001FF\r\n", ".hex", 32, 2) == [0x01020304, 0]


def test_hex_data_is_big_endian_within_record() -> None:
    data = b":080000000123456789ABCDEF38\r\n:00000001FF\r\n"
    assert parse(data, ".hex", 64, 1) == [0x0123456789ABCDEF]
    assert serialize([0x0123456789ABCDEF], ".hex", 64) == data


# ----------------------------------------------------------------- boundary widths


def boundary_words(width: int) -> list[int]:
    top = 1 << (width - 1)
    full = (1 << width) - 1
    alternating = int("10" * width, 2) >> width
    return [full, 0, 1, top, alternating, full ^ alternating, top | 1, 0, 0]


@pytest.mark.parametrize("width", BOUNDARY_WIDTHS)
@pytest.mark.parametrize("suffix", [".mif", ".hex"])
def test_boundary_width_round_trip(width: int, suffix: str) -> None:
    words = boundary_words(width)
    data = serialize(words, suffix, width)
    assert parse(data, suffix, width, len(words)) == words


@pytest.mark.parametrize("width", BOUNDARY_WIDTHS)
def test_boundary_width_hex_record_size(width: int) -> None:
    word_bytes = (width + 7) // 8
    full = (1 << width) - 1
    lines = serialize([full, 1], ".hex", width).split(b"\r\n")
    assert lines[0] == hex_record(0, 0, full.to_bytes(word_bytes, "big"))
    assert lines[1] == hex_record(0, 1, (1).to_bytes(word_bytes, "big"))
    assert lines[0][1:3] == b"%02X" % word_bytes


@pytest.mark.parametrize("width", BOUNDARY_WIDTHS)
def test_boundary_width_mif_digits(width: int) -> None:
    lines = serialize([1, 0, (1 << width) - 1], ".mif", width).split(b"\r\n")
    assert lines[9] == b"\t0  :   " + b"0" * (width - 1) + b"1;"
    assert lines[10] == b"\t1  :   " + b"0" * width + b";"
    assert lines[11] == b"\t2  :   " + b"1" * width + b";"


@pytest.mark.parametrize("width", BOUNDARY_WIDTHS)
def test_boundary_width_rejects_overflow(width: int) -> None:
    too_big = 1 << width
    with pytest.raises(MemoryFileError, match="not a"):
        serialize([too_big], ".mif", width)
    mif_error(mif(f"0 : {too_big:X};", width=width, depth=1), "does not fit", width, 1)
    mif_error(mif(f"0 : {'1' * (width + 1)};", width, 1, "BIN"), "does not fit", width, 1)
    word_bytes = (width + 7) // 8
    if width % 8:
        # Quartus keeps the low ``width`` bits of an Intel HEX word.
        record = hex_record(0, 0, too_big.to_bytes(word_bytes, "big"))
        assert parse(record + b"\n:00000001FF\n", ".hex", width, 1) == [0]
        wrong = hex_record(0, 0, bytes(word_bytes + 1))
        hex_error(wrong + b"\n:00000001FF\n", "needs 1|needs %d" % word_bytes, width, 1)


def test_width_9_and_1_literal_records() -> None:
    assert serialize([0, 0, 0, 0x1A5], ".hex", 9).split(b"\r\n")[3] == b":0200030001A555"
    assert serialize([1], ".hex", 1) == b":0100000001FE\r\n:00000001FF\r\n"
    assert parse(b":0200030001A555\n:00000001FF\n", ".hex", 9, 4) == [0, 0, 0, 0x1A5]


# --------------------------------------------------------------------- MIF syntax


def test_mif_header_any_order_case_and_whitespace() -> None:
    text = (
        b"data_radix = hex ;\r\n  Depth=\r\n4;Address_Radix\t=\tUNS;\r\n"
        b"width=8;content\r\nbegin\r\n  3 : ff ;\r\n end ;\r\n"
    )
    assert parse(text, ".mif", 8, 4) == [0, 0, 0, 0xFF]


def test_mif_comments() -> None:
    text = (
        b"-- leading comment; WIDTH=99;\n"
        b"% block comment\n spanning ; lines : 1 %\n"
        b"WIDTH=8; -- trailing\nDEPTH=4;\nADDRESS_RADIX=HEX;\nDATA_RADIX=HEX;\n"
        b"CONTENT BEGIN %inline%1 : 0A;--x\n2%c%:%c%0B;\nEND; -- done\n% tail %\n"
    )
    assert parse(text, ".mif", 8, 4) == [0, 0x0A, 0x0B, 0]


def test_mif_lf_and_crlf_equivalent() -> None:
    text = mif("0 : 12;\n[1..3] : 34;")
    expected = [0x12, 0x34, 0x34, 0x34, 0, 0, 0, 0]
    assert parse(text, ".mif", 32, 8) == expected
    assert parse(text.replace(b"\n", b"\r\n"), ".mif", 32, 8) == expected


def test_mif_range_and_multi_value_entries() -> None:
    text = mif("[0..2] : 7;\n4 : 1 2 3;\n[7..7] : 9;")
    assert parse(text, ".mif", 32, 8) == [7, 7, 7, 0, 1, 2, 3, 9]


@pytest.mark.parametrize(
    ("radix", "token", "value"),
    [
        ("BIN", "10000000000000000000000000000001", 0x80000001),
        ("OCT", "377", 0xFF),
        ("UNS", "4294967295", 0xFFFFFFFF),
        ("DEC", "19088743", 0x01234567),
        ("DEC", "-1", 0xFFFFFFFF),
        ("DEC", "-2147483648", 0x80000000),
        ("DEC", "4294967295", 0xFFFFFFFF),
        ("HEX", "89abcdef", 0x89ABCDEF),
        ("HEX", "000000000000FF", 0xFF),
    ],
)
def test_mif_data_radixes(radix: str, token: str, value: int) -> None:
    assert parse(mif(f"1 : {token};", radix=radix), ".mif", 32, 8)[1] == value


@pytest.mark.parametrize(
    ("radix", "token"),
    [("BIN", "101"), ("OCT", "5"), ("DEC", "5"), ("UNS", "5"), ("HEX", "5")],
)
def test_mif_address_radixes(radix: str, token: str) -> None:
    text = (
        f"WIDTH=8;DEPTH=8;ADDRESS_RADIX={radix};DATA_RADIX=HEX;CONTENT BEGIN {token} : 2A; END;"
    ).encode()
    assert parse(text, ".mif", 8, 8) == [0, 0, 0, 0, 0, 0x2A, 0, 0]


def test_mif_signed_dec_limits() -> None:
    assert parse(mif("0 : -128;", 8, 1, "DEC"), ".mif", 8, 1) == [0x80]
    assert parse(mif("0 : 255;", 8, 1, "DEC"), ".mif", 8, 1) == [0xFF]
    mif_error(mif("0 : -129;", 8, 1, "DEC"), "line 6: value -129 .*8 signed bits", 8, 1)
    mif_error(mif("0 : 256;", 8, 1, "DEC"), "does not fit", 8, 1)
    mif_error(mif("0 : -1;", 8, 1, "UNS"), "not a valid UNS", 8, 1)


def test_mif_unspecified_addresses_are_zero() -> None:
    assert _memfile.UNSPECIFIED_FILL == 0
    assert parse(mif("3 : 1;"), ".mif", 32, 8) == [0, 0, 0, 1, 0, 0, 0, 0]
    assert parse(mif(""), ".mif", 32, 8) == [0] * 8


def test_mif_overlap_last_wins() -> None:
    text = mif("[0..7] : 1;\n2 : 5;\n2 : 6 7;\n[3..4] : 8;")
    assert parse(text, ".mif", 32, 8) == [1, 1, 6, 8, 8, 1, 1, 1]


def test_mif_bom_is_ignored() -> None:
    assert parse(b"\xef\xbb\xbf" + mif("0 : 1;"), ".mif", 32, 8)[0] == 1


@pytest.mark.parametrize(
    ("text", "match"),
    [
        (mif("0 : 1;", width=16), "line 1: file WIDTH=16 does not match .*width 32"),
        (b"WIDTH=32;ADDRESS_RADIX=HEX;DATA_RADIX=HEX;CONTENT BEGIN END;", "missing .*DEPTH"),
        (mif("").replace(b"DEPTH=8", b"DEPTH=0"), "DEPTH must be 1"),
        (b"DEPTH=8;ADDRESS_RADIX=HEX;DATA_RADIX=HEX;CONTENT BEGIN END;", "missing .*WIDTH"),
        (mif("", radix="HEXA"), "DATA_RADIX must be"),
        (mif("8 : 1;"), "line 6: address 8 exceeds the file DEPTH 8"),
        (mif("[6..8] : 1;"), "line 6: address 8 exceeds"),
        (mif("[5..3] : 1;"), "line 6: .*reversed"),
        (mif("6 : 1 2 3;"), "run past the memory depth"),
        (mif("[0..1] : 1 2 3;"), "3 values for an address range of 2 words"),
        (mif("0 : 100000000;"), "line 6: value 100000000 does not fit in 32 bits"),
        (mif("0 : 0x1;"), "not a valid HEX"),
        (mif("0 : 1_0;"), "not a valid HEX"),
        (mif("0 : G;"), "not a valid HEX"),
        (mif("0 : 2;", radix="BIN"), "not a valid BIN"),
        (mif("0 : 8;", radix="OCT"), "not a valid OCT"),
        (mif("0 : +5;", radix="DEC"), "unexpected character '\\+'"),
        (mif("0 : ;"), "no value"),
        (mif("0 : 1"), "line 7: value 'END' is not a valid HEX number"),
        (mif("0 1;"), "expected ':'"),
        (mif("0 : 1, 2;"), "unexpected character ','"),
        (mif("[0 . . 1] : 1;"), "unexpected character '\\.'"),
        (mif("[0..1 : 1;"), "expected '\\]'"),
        (mif("0 : 1; % open"), "line 6: unterminated % comment"),
        (mif("0 : 1;").replace(b"END;\n", b""), "missing 'END;'"),
        (mif("0 : 1;").replace(b"END;", b"END"), "file ends before ';'"),
        (b"WIDTH=32;WIDTH=32;", "line 1: WIDTH is specified twice"),
        (b"WIDTH=32;\nFOO=1;", "line 2: unknown header keyword 'FOO'"),
        (mif("").replace(b"WIDTH=32", b"WIDTH=0x20"), "line 1: WIDTH must be a decimal"),
        (b"WIDTH=32", "file ends before ';'"),
        (mif("0 : 1;").replace(b"1;", b"\xe9;"), "line 6: unexpected character '\xe9'"),
        (b"", "expected a header assignment or CONTENT, got end of file"),
        (mif("-1 : 1;").replace(b"ADDRESS_RADIX=HEX", b"ADDRESS_RADIX=DEC"), "negative"),
    ],
)
def test_mif_rejects_malformed(text: bytes, match: str) -> None:
    mif_error(text, match)


def test_mif_range_dots_may_be_spaced() -> None:
    assert parse(mif("[1 .. 2] : 3;"), ".mif", 32, 8)[:4] == [0, 3, 3, 0]


def test_mif_header_number_must_be_decimal() -> None:
    text = b"WIDTH=2A;DEPTH=8;ADDRESS_RADIX=HEX;DATA_RADIX=HEX;CONTENT BEGIN END;"
    mif_error(text, "line 1: WIDTH must be a decimal number")


def test_mif_non_ascii_inside_comment_is_allowed() -> None:
    text = "-- café ☃\n".encode() + mif("0 : 1;")
    assert parse(text, ".mif", 32, 8)[0] == 1


def test_mif_error_line_numbers_follow_multiline_comment() -> None:
    text = mif("% one\ntwo\nthree %\n0 : 1;\n1 : ZZ;")
    mif_error(text, "line 10: value 'ZZ'")


def test_mif_huge_decimal_token_is_rejected_cleanly() -> None:
    text = mif("0 : " + "9" * 5000 + ";", radix="UNS")
    mif_error(text, "too large")


# ---------------------------------------------------------------- Intel HEX syntax


def test_hex_unspecified_is_zero_and_duplicates_last_win() -> None:
    data = b":040001000000002AD1\n" + hex_record(0, 1, b"\x00\x00\x00\x07") + b"\n:00000001FF\n"
    assert parse(data, ".hex", 32, 4) == [0, 7, 0, 0]


def test_hex_lowercase_blank_lines_start_records_and_trailing_whitespace() -> None:
    data = (
        b"\r\n:0400000300000000F9\r\n:040002000000002ad0\r\n\r\n"
        b":0400000500000000F7\r\n:00000001FF\r\n  \r\n\t\r\n"
    )
    assert parse(data, ".hex", 32, 4) == [0, 0, 42, 0]


def test_hex_extended_linear_address() -> None:
    depth = 0x10002
    words = [0] * depth
    words[0xFFFF] = 0x01234567
    words[0x10000] = 0x89ABCDEF
    words[0x10001] = 0x00FF0102
    data = serialize(words, ".hex", 32)
    lines = data.split(b"\r\n")
    assert lines[0xFFFF] == hex_record(0, 0xFFFF, bytes.fromhex("01234567"))
    assert lines[0x10000] == b":020000040001F9"
    assert lines[0x10001] == hex_record(0, 0, bytes.fromhex("89ABCDEF"))
    assert lines[0x10002] == hex_record(0, 1, bytes.fromhex("00FF0102"))
    assert lines[-2:] == [b":00000001FF", b""]
    assert data.count(b":02000004") == 1
    assert parse(data, ".hex", 32, depth) == words


def test_hex_extended_segment_address() -> None:
    data = b":020000021000EC\n" + hex_record(0, 2, b"\x00\x00\x00\x2a") + b"\n:00000001FF\n"
    words = parse(data, ".hex", 32, 0x10003)
    assert words[0x10002] == 42
    assert sum(1 for word in words if word) == 1


@pytest.mark.parametrize(
    ("data", "match"),
    [
        (b":040000000000002AD3\n:00000001FF\n", "line 1: checksum mismatch"),
        (b":050000000000002AD1\n:00000001FF\n", "length does not match"),
        (b":040000000000002A\n:00000001FF\n", "length does not match"),
        (b":040000000000002AD2\n", "no end-of-file record"),
        (b"040000000000002AD2\n:00000001FF\n", "line 1: not an Intel HEX record"),
        (b":040000000000002AD2 ;\n:00000001FF\n", "not an Intel HEX record"),
        (b":04000000 0000002AD2\n:00000001FF\n", "not an Intel HEX record"),
        (b":0400000000000002AD2\n:00000001FF\n", "not an Intel HEX record"),
        (b":0100000100FE\n", "end-of-file record must hold no data"),
        (b":00000006FA\n:00000001FF\n", "unsupported record type 06"),
        (b":0100000400FB\n:00000001FF\n", "extended address record must hold 2 bytes"),
        (b":00000003FD\n:00000001FF\n", "start address record must hold 4 bytes"),
        (b":020000000200FC\n:00000001FF\n", "holds 2 bytes; a 32-bit word needs 4"),
        (b":06000000000000000000FA\n:00000001FF\n", "holds 6 bytes"),
        (b":0000000000\n:00000001FF\n", "holds 0 bytes"),
        (b"", "no end-of-file record"),
    ],
)
def test_hex_rejects_malformed(data: bytes, match: str) -> None:
    hex_error(data, match)


# ---------------------------------------------------------------------- limits/API


def test_rejects_oversized_file(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_memfile, "MAX_FILE_BYTES", 100)
    with pytest.raises(MemoryFileError, match="limit is 100 bytes"):
        parse(b" " * 101, ".mif", 8, 1)
    assert _memfile.MAX_FILE_BYTES == 100
    monkeypatch.undo()
    assert _memfile.MAX_FILE_BYTES == 64 * 1024 * 1024
    assert _memfile.MAX_DEPTH == 1 << 24
    assert _memfile.MAX_WIDTH == 4096
    assert _memfile.MAX_WORD_WRITES == 67_108_864  # documented in the user guides
    # Beyond the instance, assignments still count against the write ceiling.
    with pytest.raises(MemoryFileError, match="more than 67108864 words"):
        parse(
            mif("\n".join(["[0..FFFFFF] : 0;"] * 5), 1, 1 << 24),
            ".mif",
            1,
            4,
        )


def test_word_write_budget_bounds_repeated_range_fills(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_memfile, "MAX_WORD_WRITES", 20)
    parse(mif("[0..7] : 1;\n[0..7] : 2;"), ".mif", 32, 8)
    mif_error(mif("[0..7] : 1;\n[0..7] : 2;\n[0..7] : 3;"), "line 8: .*more than 20 words")


@pytest.mark.parametrize("suffix", [".mif", ".hex"])
@pytest.mark.parametrize(
    ("width", "depth"),
    [(1, 1), (1, 17), (2, 256), (7, 100), (8, 0x10000), (8, 0x10001), (32, 300), (40, 3)],
)
def test_dump_bound_is_the_exact_worst_case(suffix: str, width: int, depth: int) -> None:
    # Alternating words never collapse into ranges: the longest dump of this geometry.
    words = [index % 2 for index in range(depth)]
    assert len(serialize(words, suffix, width)) == _memfile.dump_bound(width, depth, suffix)
    collapsed = serialize([0] * depth, suffix, width)
    assert len(collapsed) <= _memfile.dump_bound(width, depth, suffix)


def test_serialize_refuses_a_geometry_that_could_exceed_the_file_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bound = _memfile.dump_bound(32, 64, ".mif")
    monkeypatch.setattr(_memfile, "MAX_FILE_BYTES", bound)
    assert parse(serialize([1] * 64, ".mif", 32), ".mif", 32, 64) == [1] * 64
    with pytest.raises(MemoryFileError, match=r"\.mif dump of 65 words of 32 bits can reach"):
        serialize([1] * 65, ".mif", 32)
    # Refused from the geometry alone, even for contents that would collapse to a few lines.
    with pytest.raises(MemoryFileError, match="limit is"):
        _memfile.check_dump_size(32, 65, ".mif")
    _memfile.check_dump_size(32, 64, ".mif")


def test_largest_supported_geometries_fit_or_are_refused_by_size() -> None:
    _memfile.check_dump_size(32, 1 << 20, ".mif")
    _memfile.check_dump_size(32, 1 << 20, ".hex")
    with pytest.raises(MemoryFileError, match="limit is 67108864 bytes"):
        _memfile.check_dump_size(1, 1 << 24, ".mif")


def _peak_bytes(function, *args) -> int:
    import tracemalloc

    tracemalloc.start()
    try:
        function(*args)
    except MemoryFileError:
        pass
    finally:
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
    return peak


def test_hex_lines_are_not_collected_into_a_list() -> None:
    data = b"\n" * (1024 * 1024)
    with pytest.raises(MemoryFileError, match="no end-of-file record"):
        parse(data, ".hex", 8, 4)
    # The decoded text is the only allocation that grows with the input; a list of
    # every line would add at least 8 bytes per line.
    assert _peak_bytes(parse, data, ".hex", 8, 4) < 2 * len(data)


def test_hex_line_longer_than_any_record_is_refused_before_conversion() -> None:
    # One 4 MiB line: only the decoded text may grow with the input, so the line is
    # never sliced, matched or converted.
    for data in (b":" + b"0" * (4 * 1024 * 1024), b"\x00" * (4 * 1024 * 1024)):
        with pytest.raises(
            MemoryFileError,
            match=rf"HEX line 1: line has {len(data)} characters; the longest Intel HEX "
            "record has 521",
        ):
            parse(data, ".hex", 8, 4)
        assert _peak_bytes(parse, data, ".hex", 8, 4) < 2 * len(data)
    # The line number counts the lines before it.
    with pytest.raises(MemoryFileError, match="HEX line 3: line has 600 characters"):
        parse(b"\n:0100000001FE\n" + b"0" * 600 + b"\n:00000001FF\n", ".hex", 8, 4)


@pytest.mark.parametrize("eol", ["\n", "\r\n"])
def test_longest_hex_record_is_accepted_and_one_more_character_is_not(eol: str) -> None:
    word = (1 << 2040) - 2
    record = _memfile._hex_record(0x00, 0, word.to_bytes(255, "big"))
    assert len(record) == _memfile.MAX_HEX_LINE == 521
    end = ":00000001FF"
    assert parse((record + eol + end + eol).encode(), ".hex", 2040, 1) == [word]
    # The limit applies to the line as written, padding included.
    for longer in (record + " ", " " + record, record + "0"):
        with pytest.raises(MemoryFileError, match="HEX line 1: line has 522 characters"):
            parse((longer + eol + end + eol).encode(), ".hex", 2040, 1)
        # A last line without a line ending has the same limit.
        with pytest.raises(MemoryFileError, match="HEX line 2: line has 522 characters"):
            parse((eol + longer).encode(), ".hex", 2040, 1)
    # Shorter records keep their tolerated padding.
    assert parse(f" :01000000AB54 \t{eol}{end}".encode(), ".hex", 8, 1) == [0xAB]


def test_overlong_line_after_the_hex_eof_record_is_still_ignored() -> None:
    data = b":0100000007F8\n:00000001FF\n" + b"junk" * 1000
    assert parse(data, ".hex", 8, 2) == [7, 0]


def test_mif_allocates_only_words_that_reach_the_instance() -> None:
    text = (
        "WIDTH=8;\nDEPTH=16777216;\nCONTENT BEGIN\n"
        "[0..FFFFFF] : 5;\n[3..FFFFFF] : 1 2;\nFFFFF0 : 7;\nEND;\n"
    ).encode("ascii")
    assert parse(text, ".mif", 8, 6) == [5, 5, 5, 1, 2, 1]
    # A list of 2**24 words alone would take 128 MiB.
    assert _peak_bytes(parse, text, ".mif", 8, 6) < 1024 * 1024


def test_mif_keeps_only_values_that_land_in_the_instance() -> None:
    values = " ".join(["1"] * (1 << 20))
    text = f"WIDTH=8;\nDEPTH=16777216;\nCONTENT BEGIN\n0 : 7 {values};\nEND;\n".encode()
    assert parse(text, ".mif", 8, 4) == [7, 1, 1, 1]
    # The decoded text grows with the input; a list of every value would add 8 MiB.
    assert _peak_bytes(parse, text, ".mif", 8, 4) < 2 * len(text)
    ranged = mif("[1..7] : 4 5 6 7 8 9;", 8, 8)
    assert parse(ranged, ".mif", 8, 3) == [0, 4, 5]
    assert parse(ranged, ".mif", 8, 8) == [0, 4, 5, 6, 7, 8, 9, 4]
    # Values past the instance are still validated and counted.
    mif_error(mif("0 : 1 2 3 GG;", 8, 8), "not a valid HEX", 8, 1)
    mif_error(mif("6 : 1 2 3;", 8, 8), "run past the memory depth", 8, 2)


@pytest.mark.parametrize(
    "suffix", [b"% unterminated comment", b"\x01\xff binary", b"@#!", b"[0..1] : ;"]
)
def test_nothing_after_end_is_lexed(suffix: bytes) -> None:
    assert parse(mif("0 : 5;") + suffix, ".mif", 32, 8) == [5] + [0] * 7
    assert parse(mif("0 : 5;").rstrip(b"\n") + suffix, ".mif", 32, 8) == [5] + [0] * 7


def test_end_still_needs_its_terminator() -> None:
    head = b"WIDTH=8;\nDEPTH=2;\nCONTENT BEGIN\n0 : 1;\n"
    mif_error(head + b"END", "file ends before ';' after END", 8, 2)
    mif_error(head + b"END 1;", "expected ';' after END, got '1'", 8, 2)


def test_cyclic_range_is_clipped_at_the_instance_depth() -> None:
    text = mif("[2..9] : 1 2 3;", 8, 10)
    assert parse(text, ".mif", 8, 10) == [0, 0, 1, 2, 3, 1, 2, 3, 1, 2]
    assert parse(text, ".mif", 8, 4) == [0, 0, 1, 2]
    assert parse(text, ".mif", 8, 12) == [0, 0, 1, 2, 3, 1, 2, 3, 1, 2, 0, 0]


@pytest.mark.parametrize(("width", "depth"), [(0, 1), (4097, 1), (8, 0), (8, (1 << 24) + 1)])
def test_rejects_bad_geometry(width: int, depth: int) -> None:
    with pytest.raises(MemoryFileError, match="must be"):
        parse(b"", ".mif", width, depth)


def test_max_width_and_large_depth_accepted() -> None:
    word = (1 << 4096) - 1
    assert parse(serialize([word, 1], ".mif", 4096), ".mif", 4096, 2) == [word, 1]
    word = (1 << 2040) - 1
    data = serialize([word, 1], ".hex", 2040)
    assert data.startswith(b":FF000000" + b"FF" * 255)
    assert parse(data, ".hex", 2040, 2) == [word, 1]
    with pytest.raises(MemoryFileError, match="cannot hold 2041-bit words"):
        serialize([1], ".hex", 2041)
    with pytest.raises(MemoryFileError, match="cannot hold 2041-bit words"):
        parse(b":00000001FF", ".hex", 2041, 1)
    text = b"WIDTH=1;DEPTH=1048576;ADDRESS_RADIX=HEX;DATA_RADIX=BIN;CONTENT BEGIN"
    words = parse(text + b"[0..FFFFF] : 1; END;", ".mif", 1, 1 << 20)
    assert len(words) == 1 << 20 and all(words)


@pytest.mark.parametrize("suffix", [".MIF", ".Hex", ".bin", "mif", ""])
def test_rejects_unknown_suffix(suffix: str) -> None:
    with pytest.raises(MemoryFileError, match="lowercase .mif or .hex"):
        parse(mif(""), suffix, 32, 8)
    with pytest.raises(MemoryFileError, match="lowercase .mif or .hex"):
        serialize([0], suffix, 32)


@pytest.mark.parametrize("words", [[-1], [1 << 8], [True], [1.0], []])
def test_serialize_rejects_bad_words(words: list[object]) -> None:
    with pytest.raises(MemoryFileError):
        serialize(words, ".mif", 8)  # type: ignore[arg-type]


def test_error_is_value_error() -> None:
    assert issubclass(MemoryFileError, ValueError)


def test_mif_address_digits_follow_depth() -> None:
    def first_entry(depth: int) -> bytes:
        return serialize([1] + [0] * (depth - 1), ".mif", 8).split(b"\r\n")[9]

    assert first_entry(1) == b"\t0  :   00000001;"
    assert first_entry(15) == b"\t0  :   00000001;"
    assert first_entry(16) == b"\t00  :   00000001;"
    assert first_entry(256) == b"\t000  :   00000001;"
    assert first_entry(257) == b"\t000  :   00000001;"
    assert serialize([5, 5, 6], ".mif", 4).split(b"\r\n")[9:11] == [
        b"\t[0..1]  :   0101;",
        b"\t2  :   0110;",
    ]


# ------------------------------------------- semantics recorded from Quartus 25.1std
# Each case was applied with update_content_to_memory_from_file to the fixture
# instances AB (8 x 16) and W7 (7 x 100); ``expected`` is the Quartus readback
# (address 0 first) or None where Quartus refused the file.


def _quartus_rec(address: int, data: bytes) -> bytes:
    return hex_record(0, address, data)


_AB_HEAD = b"WIDTH=8;\nDEPTH=16;\nADDRESS_RADIX=HEX;\nDATA_RADIX=HEX;\nCONTENT BEGIN\n"
_EOF = b"\n:00000001FF\n"

QUARTUS_AB_CASES = [
    ("partial", _AB_HEAD + b"3 : A5;\nEND;\n", ".mif", {3: 0xA5}),
    (
        "duplicate",
        _AB_HEAD + b"[0..F] : 11;\n2 : 22;\n2 : 33;\nEND;\n",
        ".mif",
        {**{a: 0x11 for a in range(16)}, 2: 0x33},
    ),
    (
        "default radix is HEX",
        b"WIDTH=8;\nDEPTH=16;\nCONTENT BEGIN\n[0..F] : 10;\n1 : 11;\nEND;\n",
        ".mif",
        {**{a: 0x10 for a in range(16)}, 1: 0x11},
    ),
    (
        "default address radix is HEX",
        b"WIDTH=8;\nDEPTH=16;\nCONTENT BEGIN\n[0..F] : 00;\nB : 12;\nEND;\n",
        ".mif",
        {11: 0x12},
    ),
    (
        "default address radix rejects 10",
        b"WIDTH=8;\nDEPTH=16;\nCONTENT BEGIN\n[0..F] : 00;\n10 : 12;\nEND;\n",
        ".mif",
        None,
    ),
    (
        "signed DEC",
        b"WIDTH=8;\nDEPTH=16;\nADDRESS_RADIX=DEC;\nDATA_RADIX=DEC;\nCONTENT BEGIN\n"
        b"[0..15] : 0;\n0 : -1;\n1 : -128;\n2 : 255;\nEND;\n",
        ".mif",
        {0: 0xFF, 1: 0x80, 2: 0xFF},
    ),
    (
        "range repeats a value list",
        _AB_HEAD + b"[0..F] : 00;\n[0..3] : 01 02;\nEND;\n",
        ".mif",
        {0: 1, 1: 2, 2: 1, 3: 2},
    ),
    (
        "text after END is ignored",
        _AB_HEAD + b"[0..F] : 44;\nEND;\ntrailing garbage\n",
        ".mif",
        {a: 0x44 for a in range(16)},
    ),
    (
        "value list fills consecutive words",
        _AB_HEAD + b"[0..F] : 00;\n4 : 01 02 03;\nEND;\n",
        ".mif",
        {4: 1, 5: 2, 6: 3},
    ),
    ("value list past depth", _AB_HEAD + b"[0..F] : 00;\nE : 01 02 03 04;\nEND;\n", ".mif", None),
    ("value too wide", _AB_HEAD + b"[0..F] : 00;\n5 : 1FF;\nEND;\n", ".mif", None),
    (
        "smaller file DEPTH",
        b"WIDTH=8;\nDEPTH=8;\nADDRESS_RADIX=HEX;\nDATA_RADIX=HEX;\n"
        b"CONTENT BEGIN\n[0..7] : 66;\nEND;\n",
        ".mif",
        {a: 0x66 for a in range(8)},
    ),
    (
        "larger file DEPTH",
        b"WIDTH=8;\nDEPTH=32;\nADDRESS_RADIX=HEX;\nDATA_RADIX=HEX;\n"
        b"CONTENT BEGIN\n[00..1F] : 77;\n03 : 12;\nEND;\n",
        ".mif",
        {**{a: 0x77 for a in range(16)}, 3: 0x12},
    ),
    (
        "wider file WIDTH",
        _AB_HEAD.replace(b"WIDTH=8", b"WIDTH=16") + b"[0..F] : 1234;\nEND;\n",
        ".mif",
        None,
    ),
    (
        "narrower file WIDTH",
        _AB_HEAD.replace(b"WIDTH=8", b"WIDTH=4") + b"[0..F] : 9;\nEND;\n",
        ".mif",
        None,
    ),
    ("address past DEPTH", _AB_HEAD + b"[0..F] : 01;\n20 : 99;\nEND;\n", ".mif", None),
    (
        "lowercase keywords",
        b"width=8;\ndepth=16;\naddress_radix=hex;\ndata_radix=hex;\n"
        b"content begin\n[0..f] : ab;\nend;\n",
        ".mif",
        {a: 0xAB for a in range(16)},
    ),
    (
        "UNS address and OCT data",
        b"WIDTH=8;\nDEPTH=16;\nADDRESS_RADIX=UNS;\nDATA_RADIX=OCT;\n"
        b"CONTENT BEGIN\n[0..15] : 7;\n10 : 377;\nEND;\n",
        ".mif",
        {**{a: 7 for a in range(16)}, 10: 0xFF},
    ),
    (
        "comments",
        b"-- leading comment\nWIDTH=8; % block\n comment %\nDEPTH=16;\nADDRESS_RADIX=HEX;\n"
        b"DATA_RADIX=BIN;\nCONTENT BEGIN\n[0..F] : 10101010; -- trailing\nEND;\n",
        ".mif",
        {a: 0xAA for a in range(16)},
    ),
    ("missing semicolon", _AB_HEAD + b"[0..F] : 01\nEND;\n", ".mif", None),
    ("missing END", _AB_HEAD + b"[0..F] : 02;\n", ".mif", None),
    ("missing WIDTH", _AB_HEAD.replace(b"WIDTH=8;\n", b"") + b"[0..F] : 03;\nEND;\n", ".mif", None),
    (
        "missing DEPTH",
        _AB_HEAD.replace(b"DEPTH=16;\n", b"") + b"[0..F] : 04;\nEND;\n",
        ".mif",
        None,
    ),
    ("hex partial", _quartus_rec(3, b"\x77") + _EOF, ".hex", {3: 0x77}),
    ("hex record with two words", _quartus_rec(0, b"\x01\x02") + _EOF, ".hex", {0: 1, 1: 2}),
    (
        "hex record with three words",
        _quartus_rec(0, b"\x01\x02\x03") + _EOF,
        ".hex",
        {0: 1, 1: 2, 2: 3},
    ),
    (
        "hex words beyond depth are ignored",
        _quartus_rec(0x20, b"\x23") + b"\n" + _quartus_rec(1, b"\x24") + _EOF,
        ".hex",
        {1: 0x24},
    ),
    ("hex lowercase", _quartus_rec(2, b"\xab").lower() + _EOF, ".hex", {2: 0xAB}),
    (
        "hex records after EOF are ignored",
        _quartus_rec(0, b"\x25") + _EOF + _quartus_rec(1, b"\x26") + b"\n",
        ".hex",
        {0: 0x25},
    ),
    ("hex without EOF record", _quartus_rec(0, b"\x21") + b"\n", ".hex", None),
    ("hex bad checksum", _quartus_rec(0, b"\x22")[:-2] + b"00" + _EOF, ".hex", None),
]


@pytest.mark.parametrize(
    ("data", "suffix", "expected"),
    [case[1:] for case in QUARTUS_AB_CASES],
    ids=[case[0] for case in QUARTUS_AB_CASES],
)
def test_matches_quartus_on_recorded_ab_cases(data: bytes, suffix: str, expected) -> None:
    if expected is None:
        with pytest.raises(MemoryFileError):
            parse(data, suffix, 8, 16)
        return
    assert parse(data, suffix, 8, 16) == [expected.get(a, 0) for a in range(16)]


def test_matches_quartus_on_recorded_w7_cases() -> None:
    words = list(range(100))
    basic = b"\n".join(_quartus_rec(a, bytes([(a * 3 + 1) & 0x7F])) for a in range(100)) + _EOF
    assert parse(basic, ".hex", 7, 100) == [(a * 3 + 1) & 0x7F for a in words]
    # Quartus keeps the low 7 bits of each byte.
    assert parse(_quartus_rec(0, b"\x80") + _EOF, ".hex", 7, 100) == [0] * 100
    data = _quartus_rec(0, b"\xff") + b"\n" + _quartus_rec(1, b"\x81") + _EOF
    assert parse(data, ".hex", 7, 100) == [0x7F, 0x01] + [0] * 98
    mif_text = (
        b"WIDTH=7;\nDEPTH=100;\nADDRESS_RADIX=DEC;\nDATA_RADIX=BIN;\nCONTENT BEGIN\n"
        b"[0..99] : 0000000;\n0 : 1111111;\n1 : 0101010;\nEND;\n"
    )
    assert parse(mif_text, ".mif", 7, 100) == [0x7F, 0x2A] + [0] * 98


# Quartus 25.1std dumps of the odd-width fixture memories (save_content_from_memory_to_file).
# Words are the fixture contents (address 0 first, fixed-width hex); hashes cover the MIF
# body from "WIDTH=" (the vendor comment header is excluded) and the whole HEX file.
QUARTUS_ODD_WIDTH_GOLDENS = {
    "W2": (
        2,
        1,
        "1302010320210302312131202323203010131010203123030321231301303132",
        "560b3f591cf24643b117391809432d032c1f7ba5d611a2143743793da995a415",
        "f5115d9d6783c3f01f4e871ca3d9d69f9ac2d885cc8757bdae93731935211da6",
    ),
    "W7": (
        7,
        2,
        (
            "5B3F611E7162207B4D375059446C32672F4E4C2965253A6A104B04742E38022B57340E0D4A70515F"
            "486E3C05472735531168390B731531217233066D644075430F19605C136F0C3D7C2D037D0A287656"
            "1D5A661B0752694F1201185E173B1A0958463026"
        ),
        "8a741d814e0a13a50778999bd039bd81ab032ab839762ddc74bbdfd7bb423343",
        "575803cfba48248cbe613b8cf9cbf9576dff8fddd2bcb17327db8f68b7cfd44a",
    ),
    "W40": (
        40,
        10,
        (
            "A98765432118550AD1A31396F6D3EE85519CF3C1E37403054E728887E9A516AC57261EAE8116C342"
            "0122F35E90DE9E649BAAAB3EF2AA8F1BC62BDED33A1FAB5AF4C0E591A205D175F6BA1639C33A8E58"
            "82DC39E53D1FC4F9F473D81DD39396BBFBB302E8AE38C4216981478EC79B0A65DBCF0E6FF283AE9B"
            "6CDFCDB42D15F16BA180BABBE545DE2B2AAC89CC6DFEFF3A4067731D9D46E82E1A0B3C5EC0FFEE42"
        ),
        "81cf2613ab476afab2f9b7f66b3ad28014d293024fa5a87b94099186b7de3c5c",
        "19d1c8d53227a91124f01bf69336c7ca54a4adfe4b0dad488b4f5b4cd88541d4",
    ),
    "AB": (
        8,
        2,
        "C5E48F73F725AE12353B834369D7D21E",
        "4f67d07c1a1b979b6ff9195adf416964bf3d7db4f52914db0da5b535ac62d083",
        "180811fc3a20eb82b53915fe8582a4404796a777791cbb5b6e37b14c4f1182b7",
    ),
}


@pytest.mark.parametrize("name", sorted(QUARTUS_ODD_WIDTH_GOLDENS))
def test_serialize_matches_quartus_dumps_for_odd_widths(name: str) -> None:
    width, digits, text, mif_body_sha, hex_sha = QUARTUS_ODD_WIDTH_GOLDENS[name]
    words = [int(text[i : i + digits], 16) for i in range(0, len(text), digits)]
    mif_dump = serialize(words, ".mif", width)
    body = mif_dump[mif_dump.index(b"WIDTH=") :]
    assert hashlib.sha256(body).hexdigest() == mif_body_sha
    hex_dump = serialize(words, ".hex", width)
    assert hashlib.sha256(hex_dump).hexdigest() == hex_sha
    assert parse(mif_dump, ".mif", width, len(words)) == words
    assert parse(hex_dump, ".hex", width, len(words)) == words

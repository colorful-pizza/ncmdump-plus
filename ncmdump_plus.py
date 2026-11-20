#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ncmdump-plus — 网易云音乐 NCM 文件解密工具（单文件版）

基于 ww-rm/ncmdump-py 二次开发：https://github.com/ww-rm/ncmdump-py

用法：
    直接把 .ncm 文件（或包含 .ncm 的文件夹）拖到本文件上，即可解密到原目录。
    命令行运行：python ncmdump_plus.py [文件/文件夹 ...] [选项]
    不带参数运行时，处理脚本所在目录下的全部 .ncm 文件。

依赖：mutagen（pip install mutagen）
"""

import argparse
import base64
import binascii
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional, Tuple
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

__version__ = "0.2.0"

# ---------------------------------------------------------------------------
# 控制台输出
# ---------------------------------------------------------------------------


def setup_console() -> None:
    """让 Windows 控制台/管道输出以 UTF-8 编码，避免中文乱码或崩溃。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 纯 Python AES-128-ECB（仅解密）
#
# NCM 文件里 AES 只用于解密 RC4 密钥和元数据（各约一百字节到几 KB），
# 纯 Python 实现毫秒级完成，因此不需要 pycryptodome 这类带二进制的依赖。
# ---------------------------------------------------------------------------

_SBOX = bytes.fromhex(
    "637c777bf26b6fc53001672bfed7ab76"
    "ca82c97dfa5947f0add4a2af9ca472c0"
    "b7fd9326363ff7cc34a5e5f171d83115"
    "04c723c31896059a071280e2eb27b275"
    "09832c1a1b6e5aa0523bd6b329e32f84"
    "53d100ed20fcb15b6acbbe394a4c58cf"
    "d0efaafb434d338545f9027f503c9fa8"
    "51a3408f929d38f5bcb6da2110fff3d2"
    "cd0c13ec5f974417c4a77e3d645d1973"
    "60814fdc222a908846eeb814de5e0bdb"
    "e0323a0a4906245cc2d3ac629195e479"
    "e7c8376d8dd54ea96c56f4ea657aae08"
    "ba78252e1ca6b4c6e8dd741f4bbd8b8a"
    "703eb5664803f60e613557b986c11d9e"
    "e1f8981169d98e949b1e87e9ce5528df"
    "8ca1890dbfe6426841992d0fb054bb16"
)
_INV_SBOX = bytearray(256)
for _i, _v in enumerate(_SBOX):
    _INV_SBOX[_v] = _i
_RCON = (0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36)


def _xtime(a: int) -> int:
    a <<= 1
    return (a ^ 0x1B) & 0xFF if a & 0x100 else a


# 预计算 InvMixColumns 用到的乘法表
_MUL9 = [_xtime(_xtime(_xtime(x))) ^ x for x in range(256)]
_MUL11 = [_xtime(_xtime(_xtime(x))) ^ _xtime(x) ^ x for x in range(256)]
_MUL13 = [_xtime(_xtime(_xtime(x))) ^ _xtime(_xtime(x)) ^ x for x in range(256)]
_MUL14 = [_xtime(_xtime(_xtime(x))) ^ _xtime(_xtime(x)) ^ _xtime(x) for x in range(256)]


class AES128ECB:
    """AES-128 ECB，仅解密（NCM 只需要解密）。"""

    def __init__(self, key: bytes) -> None:
        if len(key) != 16:
            raise ValueError(f"AES-128 密钥长度应为 16 字节，实际 {len(key)}")
        self._round_keys = self._expand_key(key)

    @staticmethod
    def _expand_key(key: bytes) -> List[List[int]]:
        # 标准密钥扩展：44 个 32 位字，每轮密钥取 4 个字
        words = [list(key[4 * i: 4 * i + 4]) for i in range(4)]
        for i in range(4, 44):
            tmp = list(words[i - 1])
            if i % 4 == 0:
                tmp = tmp[1:] + tmp[:1]  # RotWord
                tmp = [_SBOX[b] for b in tmp]  # SubWord
                tmp[0] ^= _RCON[i // 4 - 1]  # Rcon
            words.append([words[i - 4][j] ^ tmp[j] for j in range(4)])
        # 展平为 11 个 16 字节轮密钥，字节序与状态一致
        return [sum(words[4 * r: 4 * r + 4], []) for r in range(11)]

    @staticmethod
    def _add_round_key(state: List[int], rk: List[int]) -> None:
        for i in range(16):
            state[i] ^= rk[i]

    @staticmethod
    def _inv_shift_rows(state: List[int]) -> None:
        # 行 r 循环右移 r 位；state 布局为列优先（FIPS-197）
        for r in range(1, 4):
            row = [state[r + 4 * c] for c in range(4)]
            row = row[-r:] + row[: 4 - r]
            for c in range(4):
                state[r + 4 * c] = row[c]

    @staticmethod
    def _inv_sub_bytes(state: List[int]) -> None:
        for i in range(16):
            state[i] = _INV_SBOX[state[i]]

    @staticmethod
    def _inv_mix_columns(state: List[int]) -> None:
        for c in range(4):
            col = state[4 * c: 4 * c + 4]
            state[4 * c + 0] = _MUL14[col[0]] ^ _MUL11[col[1]] ^ _MUL13[col[2]] ^ _MUL9[col[3]]
            state[4 * c + 1] = _MUL9[col[0]] ^ _MUL14[col[1]] ^ _MUL11[col[2]] ^ _MUL13[col[3]]
            state[4 * c + 2] = _MUL13[col[0]] ^ _MUL9[col[1]] ^ _MUL14[col[2]] ^ _MUL11[col[3]]
            state[4 * c + 3] = _MUL11[col[0]] ^ _MUL13[col[1]] ^ _MUL9[col[2]] ^ _MUL14[col[3]]

    def decrypt_block(self, block: bytes) -> bytes:
        state = list(block)
        rk = self._round_keys
        self._add_round_key(state, rk[10])
        for rnd in range(9, 0, -1):
            self._inv_shift_rows(state)
            self._inv_sub_bytes(state)
            self._add_round_key(state, rk[rnd])
            self._inv_mix_columns(state)
        self._inv_shift_rows(state)
        self._inv_sub_bytes(state)
        self._add_round_key(state, rk[0])
        return bytes(state)

    def decrypt(self, data: bytes) -> bytes:
        if len(data) % 16 != 0:
            raise ValueError(f"密文长度应为 16 的倍数，实际 {len(data)}")
        return b"".join(self.decrypt_block(data[i: i + 16]) for i in range(0, len(data), 16))

    @staticmethod
    def pkcs7_unpad(data: bytes) -> bytes:
        if not data or len(data) % 16 != 0:
            raise ValueError("填充数据无效")
        pad = data[-1]
        if not 1 <= pad <= 16 or data[-pad:] != bytes([pad]) * pad:
            raise ValueError("PKCS7 填充校验失败")
        return data[:-pad]


# ---------------------------------------------------------------------------
# 图片识别（替代 imghdr + Pillow：识别类型、MIME、分辨率）
# ---------------------------------------------------------------------------


def image_type(data: bytes) -> Optional[str]:
    """按魔数识别图片类型，返回 'jpeg'/'png'/...，无法识别返回 None。"""
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if data.startswith(b"BM"):
        return "bmp"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


_MIME_MAP = {
    "jpeg": "image/jpeg",
    "png": "image/png",
    "gif": "image/gif",
    "bmp": "image/bmp",
    "webp": "image/webp",
}


def image_mime(data: bytes) -> str:
    kind = image_type(data)
    return _MIME_MAP.get(kind, "application/octet-stream")


def image_size(data: bytes) -> Optional[Tuple[int, int]]:
    """解析图片分辨率 (宽, 高)。支持 jpeg/png/gif/bmp，失败返回 None。"""
    try:
        kind = image_type(data)
        if kind == "png" and len(data) >= 24:
            return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
        if kind == "gif" and len(data) >= 10:
            return int.from_bytes(data[6:8], "little"), int.from_bytes(data[8:10], "little")
        if kind == "bmp" and len(data) >= 26:
            return int.from_bytes(data[18:22], "little"), int.from_bytes(data[22:26], "little")
        if kind == "jpeg":
            return _jpeg_size(data)
    except Exception:
        pass
    return None


def _jpeg_size(data: bytes) -> Optional[Tuple[int, int]]:
    """扫描 JPEG 的 SOF 段获取分辨率。"""
    # 跳过 FFD8 与 APP0/APP1 等段，找到 SOF0/1/2/...（C0-CF，排除 C4/C8/CC）
    sof_markers = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                   0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
    pos = 2
    limit = min(len(data), 512 * 1024)
    while pos + 4 <= limit:
        if data[pos] != 0xFF:
            pos += 1
            continue
        marker = data[pos + 1]
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:  # 无长度段
            pos += 2
            continue
        if pos + 4 > limit:
            break
        seg_len = int.from_bytes(data[pos + 2: pos + 4], "big")
        if seg_len < 2:
            break
        if marker in sof_markers and pos + 9 <= limit:
            height = int.from_bytes(data[pos + 5: pos + 7], "big")
            width = int.from_bytes(data[pos + 7: pos + 9], "big")
            return width, height
        pos += 2 + seg_len
    return None


# ---------------------------------------------------------------------------
# NCM 解密
# ---------------------------------------------------------------------------


class NCMError(Exception):
    """NCM 处理错误（可直接展示给用户）。"""


class NotNCMFile(NCMError):
    pass


class CorruptedNCM(NCMError):
    pass


class MetadataError(NCMError):
    pass


def parse_music_payload(decoded: bytes) -> Optional[dict]:
    """AES 解密后的 "music:{json}" 载荷 → 元数据 dict。

    NCM 元数据段与 163 key 共用（同加密体系）。dj 类型取 mainMusic。
    """
    sep = decoded.find(b":")
    if sep < 0:
        raise MetadataError("元数据结构异常（缺少类型分隔符）")
    kind = decoded[:sep].decode("ascii", "replace")
    try:
        data = json.loads(decoded[sep + 1:].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise MetadataError(f"元数据 JSON 解析失败：{e}")
    if kind == "dj":
        data = data.get("mainMusic") or {}
    elif kind != "music":
        raise MetadataError(f"未知的元数据类型：{kind!r}")
    return data if isinstance(data, dict) else None


class _MusicMetadataMixin:
    """网易云歌曲元数据访问器（NCM 解密与 163 key 增强共用）。"""

    metadata: Optional[dict] = None

    @staticmethod
    def _clean_id(value) -> str:
        """归一化 ID：0 / 空串 / 空白都视为不存在，返回空字符串。"""
        s = str(value).strip() if value is not None else ""
        return "" if s in ("", "0") else s

    @property
    def music_name(self) -> str:
        return str(self.metadata.get("musicName", "")).strip() if self.metadata else ""

    @property
    def artists(self) -> List[str]:
        if not self.metadata:
            return []
        return [str(a[0]) for a in self.metadata.get("artist", []) if a]

    @property
    def album(self) -> str:
        return str(self.metadata.get("album", "")).strip() if self.metadata else ""

    @property
    def album_id(self) -> int:
        return int(self.metadata.get("albumId", 0) or 0) if self.metadata else 0

    @property
    def album_pic_url(self) -> str:
        return str(self.metadata.get("albumPic", "")).strip() if self.metadata else ""

    @property
    def bitrate(self) -> int:
        return int(self.metadata.get("bitrate", 0) or 0) if self.metadata else 0

    @property
    def duration_ms(self) -> int:
        return int(self.metadata.get("duration", 0) or 0) if self.metadata else 0

    @property
    def music_id(self) -> str:
        return self._clean_id(self.metadata.get("musicId")) if self.metadata else ""

    @property
    def artist_ids(self) -> List[str]:
        if not self.metadata:
            return []
        return [i for i in (self._clean_id(a[1]) for a in self.metadata.get("artist", [])
                            if a and len(a) > 1) if i]

    @property
    def mv_id(self) -> str:
        return self._clean_id(self.metadata.get("mvId")) if self.metadata else ""

    @property
    def alias(self) -> List[str]:
        if not self.metadata:
            return []
        return [str(a).strip() for a in self.metadata.get("alias", []) if str(a).strip()]

    @property
    def trans_names(self) -> List[str]:
        if not self.metadata:
            return []
        return [str(a).strip() for a in self.metadata.get("transNames", []) if str(a).strip()]

    @property
    def raw_json_text(self) -> str:
        """元数据的紧凑单行 JSON（整包存档用）。"""
        return json.dumps(self.metadata or {}, ensure_ascii=False, separators=(",", ":"))


class NcmFile(_MusicMetadataMixin):
    """解析并解密一个 .ncm 文件。"""

    MAGIC = b"CTENFDAM"
    AES_KEY_RC4 = bytes.fromhex("687A4852416D736F356B496E62617857")
    AES_KEY_META = bytes.fromhex("2331346C6A6B5F215C5D2630553C2728")
    META_PREFIX = b"163 key(Don't modify):"
    KEY_PREFIX = b"neteasecloudmusic"

    def __init__(self, path) -> None:
        self.path = Path(path)
        self._parse()

    # -- 文件结构解析 -------------------------------------------------------

    def _parse(self) -> None:
        try:
            raw = self.path.read_bytes()
        except OSError as e:
            raise NCMError(f"无法读取文件：{e}")

        def take(size: int, what: str) -> bytes:
            nonlocal pos
            if size < 0 or pos + size > len(raw):
                raise CorruptedNCM(f"文件不完整或已损坏（读取{what}时越界）")
            chunk = raw[pos: pos + size]
            pos += size
            return chunk

        pos = 0
        if len(raw) < 8 or raw[:8] != self.MAGIC:
            raise NotNCMFile("不是有效的 NCM 文件（文件头不匹配）")
        pos = 8
        take(2, "保留字段")  # 2 字节未知

        key_len = int.from_bytes(take(4, "密钥长度"), "little")
        self._key_enc = take(key_len, "密钥数据")

        meta_len = int.from_bytes(take(4, "元数据长度"), "little")
        self._meta_enc = take(meta_len, "元数据数据")
        self.has_metadata = meta_len > 0

        take(4, "CRC32")  # 原版即不校验，仅跳过
        take(5, "保留字段")

        cover_len = int.from_bytes(take(4, "封面长度"), "little")
        self.cover_data = take(cover_len, "封面数据") or None

        self._audio_enc = take(len(raw) - pos, "音频数据")

    # -- 解密 ---------------------------------------------------------------

    def decrypt(self) -> "NcmFile":
        self._decrypt_key()
        self._decrypt_metadata()
        self._decrypt_audio()
        return self

    def _decrypt_key(self) -> None:
        buf = bytes(b ^ 0x64 for b in self._key_enc)
        try:
            buf = AES128ECB(self.AES_KEY_RC4).decrypt(buf)
            buf = AES128ECB.pkcs7_unpad(buf)
        except ValueError as e:
            raise CorruptedNCM(f"密钥解密失败，文件可能损坏：{e}")
        if not buf.startswith(self.KEY_PREFIX):
            raise CorruptedNCM("密钥校验失败，文件可能损坏")
        self._rc4_key = buf[len(self.KEY_PREFIX):]

    def _decrypt_metadata(self) -> None:
        self.metadata: Optional[dict] = None
        if not self.has_metadata:
            return
        buf = bytes(b ^ 0x63 for b in self._meta_enc)
        if not buf.startswith(self.META_PREFIX):
            raise MetadataError("元数据格式异常（前缀不匹配）")
        try:
            buf = base64.b64decode(buf[len(self.META_PREFIX):], validate=True)
            buf = AES128ECB(self.AES_KEY_META).decrypt(buf)
            buf = AES128ECB.pkcs7_unpad(buf)
        except (ValueError, binascii.Error) as e:
            raise MetadataError(f"元数据解密失败：{e}")

        self.metadata = parse_music_payload(buf)

    def _decrypt_audio(self) -> None:
        # 与原版相同的 RC4 KSA
        key = self._rc4_key
        s_box = list(range(256))
        j = 0
        for i in range(256):
            j = (j + s_box[i] + key[i % len(key)]) & 0xFF
            s_box[i], s_box[j] = s_box[j], s_box[i]
        key_box = bytearray(256)
        for i in range(256):
            jj = (i + 1) & 0xFF
            s_j = s_box[jj]
            s_jj = s_box[(s_j + jj) & 0xFF]
            key_box[i] = s_box[(s_jj + s_j) & 0xFF]

        # 密钥流以 256 字节为周期，用大整数异或一次完成（80MB 亚秒级）
        enc = self._audio_enc
        n = len(enc)
        keystream = (bytes(key_box) * (n // 256 + 1))[:n]
        plain = int.from_bytes(enc, "little") ^ int.from_bytes(keystream, "little")
        self.audio_data = plain.to_bytes(n, "little")

    @property
    def audio_format(self) -> str:
        """按音频魔数判定实际格式；元数据声明仅作交叉验证。"""
        head = self.audio_data[:4]
        if head[:4] == b"fLaC":
            fmt = "flac"
        elif head[:3] == b"ID3" or (len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0):
            fmt = "mp3"
        else:
            declared = str(self.metadata.get("format", "")).lower() if self.metadata else ""
            if declared in ("mp3", "flac"):
                return declared
            raise NCMError("无法识别音频格式（既不是 MP3 也不是 FLAC）")
        declared = str(self.metadata.get("format", "")).lower() if self.metadata else ""
        if declared and declared != fmt:
            print(f"    [提示] 元数据声明格式为 {declared}，实际检测为 {fmt}，以实际为准")
        return fmt


# ---------------------------------------------------------------------------
# 163 key 增强（网易云客户端直接下载的 mp3/flac 彩蛋）
#
# 网易云下载的音乐虽已解密，但标签里内嵌 "163 key(Don't modify):..." 加密元数据，
# 加密体系与 NCM 元数据段完全相同（同一 AES 密钥）。本模块提取并解密它，
# 然后原地补全标签——音频数据一个字节都不动。
# ---------------------------------------------------------------------------

_163_KEY_PREFIX = NcmFile.META_PREFIX.decode("ascii")


class No163Key(NCMError):
    """未在音频标签中找到可解密的 163 key 元数据。"""


def _decrypt_163_key_text(text: str) -> dict:
    """解密一条 "163 key(Don't modify):..." 文本，返回元数据 dict；失败抛异常。"""
    payload = text.split(_163_KEY_PREFIX, 1)[1].strip()
    decoded = base64.b64decode(payload, validate=True)
    plain = AES128ECB(NcmFile.AES_KEY_META).decrypt(decoded)
    plain = AES128ECB.pkcs7_unpad(plain)
    return parse_music_payload(plain)


class EnrichedFile(_MusicMetadataMixin):
    """已解密的网易云下载音乐（内嵌 163 key），用于原地标签增强。"""

    def __init__(self, path) -> None:
        self.path = Path(path)
        self.metadata: Optional[dict] = None
        self.has_metadata = False
        self.cover_data = self._extract_embedded_cover()
        self._extract_metadata()

    def _extract_embedded_cover(self) -> Optional[bytes]:
        """读取文件现有的内嵌封面（增强时与网络封面做分辨率比较用）。"""
        try:
            if self.path.suffix.lower() == ".mp3":
                from mutagen.id3 import ID3
                frames = ID3(self.path).getall("APIC")
                return frames[0].data if frames else None
            if self.path.suffix.lower() == ".flac":
                from mutagen.flac import FLAC
                pics = FLAC(self.path).pictures
                return pics[0].data if pics else None
        except Exception:
            pass
        return None

    def _extract_metadata(self) -> None:
        """从标签中收集所有文本，逐个尝试解密 163 key，取第一个成功的。"""
        suffix = self.path.suffix.lower()
        texts: List[str] = []
        try:
            if suffix == ".mp3":
                from mutagen.id3 import ID3
                tags = ID3(self.path)
                texts = [str(tags[k]) for k in tags.keys()]
            elif suffix == ".flac":
                from mutagen.flac import FLAC
                audio = FLAC(self.path)
                texts = [v for k in audio.keys() for v in audio[k]]
            else:
                raise No163Key(f"不支持的音频格式：{suffix}")
        except NCMError:
            raise
        except Exception as e:
            raise NCMError(f"读取音频标签失败：{e}")

        for text in texts:
            if _163_KEY_PREFIX not in text:
                continue
            try:
                self.metadata = _decrypt_163_key_text(text)
            except Exception:
                continue  # 截断/损坏的 key（网易云常写双份，取能解的那份）
            self.has_metadata = True
            return
        raise No163Key("未找到可解密的 163 key 元数据")


# ---------------------------------------------------------------------------
# 标签写入（mutagen）
# ---------------------------------------------------------------------------


def netease_tag_values(ncm: NcmFile) -> dict:
    """精选溯源字段（键→值，空值不出现）。多名字段用 ' / ' 连接，ID 列表用 ',' 连接。"""
    values: dict = {}
    if ncm.music_id:
        values["song_id"] = ncm.music_id
        values["song_url"] = f"https://music.163.com/song?id={ncm.music_id}"
    if ncm.artist_ids:
        values["artist_ids"] = ",".join(ncm.artist_ids)
    if ncm.album_id:
        values["album_id"] = str(ncm.album_id)
    if ncm.mv_id:
        values["mv_id"] = ncm.mv_id
    if ncm.album_pic_url:
        values["album_pic"] = ncm.album_pic_url
    if ncm.alias:
        values["alias"] = " / ".join(ncm.alias)
    if ncm.trans_names:
        values["trans_names"] = " / ".join(ncm.trans_names)
    return values


def print_trace_line(ncm, args) -> None:
    """打印溯源标签汇总行（NCM 解密与增强模式共用）。"""
    if not ncm.metadata:
        return
    nv = netease_tag_values(ncm)
    trace_bits = [f"{label}={nv[key]}"
                  for key, label in (("song_id", "songId"), ("album_id", "albumId"),
                                     ("mv_id", "mvId")) if key in nv]
    extras = [name for key, name in (("alias", "别名"), ("trans_names", "翻译名")) if key in nv]
    trace = "溯源标签：" + (" ".join(trace_bits) if trace_bits else "无可用ID")
    if extras:
        trace += "（含" + "/".join(extras) + "）"
    if args.embed_metadata:
        trace += "，整包JSON已嵌入标签"
    print(f"    {trace}")


def write_tags(path: Path, ncm: NcmFile, cover_data: Optional[bytes], release_date: str = "",
               embed_metadata: bool = False) -> None:
    """把标题/歌手/专辑/封面/发行时间写入音频文件，失败时抛出异常。

    embed_metadata 为 True 时，额外把完整元数据 JSON 存档嵌入标签
    （MP3: GEOB 帧 / FLAC: NETEASE_METADATA 键），默认不写入。
    """
    if path.suffix.lower() == ".mp3":
        _write_tags_mp3(path, ncm, cover_data, release_date, embed_metadata)
    else:
        _write_tags_flac(path, ncm, cover_data, release_date, embed_metadata)


def _write_tags_mp3(path: Path, ncm: NcmFile, cover: Optional[bytes], release_date: str,
                    embed_metadata: bool = False) -> None:
    from mutagen.id3 import (APIC, GEOB, ID3, TALB, TIT2, TIT3, TPE1, TPE2, TXXX,
                             TDRC, WXXX, Encoding, PictureType)

    try:
        tags = ID3(path)
    except ID3NoHeader:
        tags = ID3()

    def _set(frame_key: str, frame) -> None:
        tags.delall(frame_key)
        tags.add(frame)

    artists = "/".join(ncm.artists) or "未知歌手"
    _set("TIT2", TIT2(text=ncm.music_name or path.stem, encoding=Encoding.UTF8))
    _set("TALB", TALB(text=ncm.album or "未知专辑", encoding=Encoding.UTF8))
    _set("TPE1", TPE1(text=artists, encoding=Encoding.UTF8))
    _set("TPE2", TPE2(text=artists, encoding=Encoding.UTF8))
    if release_date:
        _set("TDRC", TDRC(text=release_date, encoding=Encoding.UTF8))
    if cover:
        mime = image_mime(cover)
        tags.delall("APIC")
        tags.add(APIC(type=PictureType.COVER_FRONT, mime=mime, desc="Cover", data=cover))

    # 网易云溯源与存档标签（元数据缺失时整体跳过）
    if ncm.metadata:
        nv = netease_tag_values(ncm)

        def _set_txxx(desc: str, value: str) -> None:
            _set(f"TXXX:{desc}", TXXX(encoding=Encoding.UTF8, desc=desc, text=[value]))

        if "song_id" in nv:
            _set_txxx("NetEase Song Id", nv["song_id"])
            _set("WXXX:NetEase Song Page",
                 WXXX(encoding=Encoding.UTF8, url=nv["song_url"], desc="NetEase Song Page"))
        if "artist_ids" in nv:
            _set_txxx("NetEase Artist Ids", nv["artist_ids"])
        if "album_id" in nv:
            _set_txxx("NetEase Album Id", nv["album_id"])
        if "mv_id" in nv:
            _set_txxx("NetEase MV Id", nv["mv_id"])
        if "album_pic" in nv:
            _set_txxx("NetEase Album Pic", nv["album_pic"])
        if "alias" in nv:
            _set_txxx("NetEase Alias", nv["alias"])
        if "trans_names" in nv:
            _set_txxx("NetEase Trans Names", nv["trans_names"])
            _set("TIT3", TIT3(encoding=Encoding.UTF8, text=[nv["trans_names"]]))
        if embed_metadata:
            _set("GEOB:NetEase raw metadata",
                 GEOB(encoding=Encoding.UTF8, mime="application/json", filename="metadata.json",
                      desc="NetEase raw metadata", data=ncm.raw_json_text.encode("utf-8")))

    # 文件尾部若带有 ID3v1 尾签（网易云下载文件常见），mutagen 默认会用 Latin-1
    # 重写它（中文变 '?'）。这里原样保留：保存时移除，再把原字节写回去。
    tail = None
    try:
        tail = path.read_bytes()[-128:]
    except OSError:
        tail = None
    keep_v1 = bool(tail) and tail[:3] == b"TAG"
    tags.save(path, v1=0)
    if keep_v1:
        with open(path, "ab") as f:
            f.write(tail)


def _write_tags_flac(path: Path, ncm: NcmFile, cover: Optional[bytes], release_date: str,
                     embed_metadata: bool = False) -> None:
    from mutagen.flac import FLAC, Picture
    from mutagen.id3 import PictureType

    audio = FLAC(path)
    artists = ncm.artists or ["未知歌手"]
    audio["title"] = ncm.music_name or path.stem
    audio["artist"] = artists
    audio["album"] = ncm.album or "未知专辑"
    audio["albumartist"] = "/".join(artists)
    if release_date:
        audio["date"] = release_date

    if cover:
        audio.clear_pictures()
        pic = Picture()
        pic.type = PictureType.COVER_FRONT
        pic.mime = image_mime(cover)
        pic.data = cover
        size = image_size(cover)
        pic.width, pic.height = size if size else (0, 0)
        pic.depth = 24
        audio.add_picture(pic)

    # 网易云溯源与存档标签（Vorbis 评论允许任意自定义键，元数据缺失时整体跳过）
    if ncm.metadata:
        nv = netease_tag_values(ncm)
        vorbis_keys = {
            "song_id": "NETEASE_SONGID",
            "song_url": "NETEASE_SONGURL",
            "artist_ids": "NETEASE_ARTISTIDS",
            "album_id": "NETEASE_ALBUMID",
            "mv_id": "NETEASE_MVID",
            "album_pic": "NETEASE_ALBUMPIC",
            "alias": "NETEASE_ALIAS",
            "trans_names": "NETEASE_TRANSNAMES",
        }
        for key, vorbis_key in vorbis_keys.items():
            if key in nv:
                audio[vorbis_key] = nv[key]
        if embed_metadata:
            audio["NETEASE_METADATA"] = ncm.raw_json_text

    audio.save()


try:  # mutagen 的异常类，延迟导入也保持可用
    from mutagen.id3 import ID3NoHeaderError as ID3NoHeader
except Exception:  # pragma: no cover
    class ID3NoHeader(Exception):
        pass


# ---------------------------------------------------------------------------
# 网络请求（urllib 标准库，自动跟随系统/环境变量代理）
# ---------------------------------------------------------------------------

_NET_UA = f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) ncmdump-plus/{__version__}"
_NET_TIMEOUT = 10          # 秒
_COVER_MAX_BYTES = 20 * 1024 * 1024   # 封面下载上限 20MB


class NetworkError(NCMError):
    """网络请求失败（原因已带在消息里，可直接展示）。"""


def http_get_bytes(url: str, timeout: float = _NET_TIMEOUT,
                   max_bytes: int = _COVER_MAX_BYTES,
                   headers: Optional[dict] = None) -> bytes:
    """GET 一个 URL 并返回响应体。任何失败都以 NetworkError 抛出。"""
    req_headers = {"User-Agent": _NET_UA}
    if headers:
        req_headers.update(headers)
    req = Request(url, headers=req_headers)
    try:
        with urlopen(req, timeout=timeout) as res:
            status = getattr(res, "status", 200) or 200
            if status >= 400:
                raise NetworkError(f"HTTP {status}")
            data = res.read(max_bytes + 1)
    except HTTPError as e:
        raise NetworkError(f"HTTP {e.code}（服务器拒绝或链接失效）")
    except TimeoutError:
        raise NetworkError(f"连接超时（{timeout:g} 秒）")
    except URLError as e:
        raise NetworkError(f"连接失败（{getattr(e, 'reason', e)}）")
    except OSError as e:
        raise NetworkError(f"网络错误（{e}）")
    if len(data) > max_bytes:
        raise NetworkError(f"数据超过 {max_bytes // (1024 * 1024)}MB 上限")
    return data


# ---------------------------------------------------------------------------
# 封面选择：优先网络高清，与内嵌分辨率比较后择优
# ---------------------------------------------------------------------------


def select_cover(ncm: NcmFile) -> Optional[bytes]:
    """选择要写入的封面数据，返回 None 表示无封面。过程信息直接打印。"""

    embedded = ncm.cover_data
    embedded_size = image_size(embedded) if embedded else None

    # 1. 尝试从网易云 CDN 拉取网络封面
    network: Optional[bytes] = None
    network_size: Optional[Tuple[int, int]] = None
    url = ncm.album_pic_url
    if url:
        print("    正在从网易云 CDN 获取网络封面 ...")
        try:
            data = http_get_bytes(url)
            if image_type(data) is None:
                raise NetworkError("返回的数据不是图片")
            network = data
            network_size = image_size(data) or (0, 0)
        except NetworkError as e:
            print(f"    [警告] 网络封面获取失败（{e}），回退到内嵌封面")
    else:
        print("    [提示] 元数据中没有封面 URL，跳过网络封面获取")

    # 2. 择优：仅当网络封面分辨率严格更高时才使用网络封面
    if network is not None:
        net_w, net_h = network_size
        if embedded is None:
            print(f"    封面：无内嵌封面，使用网络封面（{net_w}×{net_h}，{len(network) // 1024} KB）")
            return network
        if embedded_size is None:
            print(f"    [提示] 内嵌封面分辨率无法解析，保守保留内嵌封面"
                  f"（网络版为 {net_w}×{net_h}）")
            return embedded
        if net_w * net_h > embedded_size[0] * embedded_size[1]:
            print(f"    封面：网络 {net_w}×{net_h} 优于内嵌 "
                  f"{embedded_size[0]}×{embedded_size[1]}，采用网络高清封面")
            return network
        print(f"    封面：内嵌 {embedded_size[0]}×{embedded_size[1]} "
              f"不劣于网络 {net_w}×{net_h}，保留内嵌封面")
        return embedded

    # 3. 网络封面不可用（失败或无 URL）时的兜底
    if embedded:
        dims = f"{embedded_size[0]}×{embedded_size[1]}" if embedded_size else "未知分辨率"
        print(f"    封面：使用内嵌封面（{dims}，{len(embedded) // 1024} KB）")
        return embedded
    print("    [警告] 内嵌封面与网络封面均不可用，输出文件将没有封面")
    return None


# ---------------------------------------------------------------------------
# 专辑发行时间抓取（双通道：v1 公开接口 → 旧接口 + Cookie 兜底）
# ---------------------------------------------------------------------------

_CN_TZ = timezone(timedelta(hours=8))  # 网易云时间戳为中国时区零点，固定按东八区换算

# (URL 模板, 附加请求头) —— 通道按顺序尝试
_ALBUM_API_CHANNELS = (
    ("https://music.163.com/api/v1/album/{id}", None),
    ("https://music.163.com/api/album/{id}", {"Cookie": "os=pc; appver=2.9.7"}),
)


def fetch_release_date(album_id: int) -> str:
    """抓取专辑发行日期，返回 'YYYY-MM-DD'；所有通道失败则返回 ''（不抛异常）。"""
    for i, (tpl, extra) in enumerate(_ALBUM_API_CHANNELS):
        url = tpl.format(id=album_id)
        try:
            data = http_get_bytes(url, headers=extra)
            payload = json.loads(data.decode("utf-8"))
            if payload.get("code") != 200:
                raise NetworkError(f"接口返回 code={payload.get('code')}")
            publish_ms = (payload.get("album") or {}).get("publishTime")
            if not publish_ms:
                raise NetworkError("接口中没有发行时间字段")
            dt = datetime.fromtimestamp(publish_ms / 1000, _CN_TZ)
            date = dt.strftime("%Y-%m-%d")
            print(f"    发行时间：{date}（通道{i + 1}）")
            return date
        except (NetworkError, ValueError) as e:
            reason = f"通道{i + 1}失败（{e}）"
            if i + 1 < len(_ALBUM_API_CHANNELS):
                print(f"    [提示] 发行时间{reason}，尝试下一通道")
            else:
                print(f"    [警告] 专辑发行时间获取失败，已留空 —— {reason}")
    return ""


# ---------------------------------------------------------------------------
# 文件名与输出
# ---------------------------------------------------------------------------

_ILLEGAL_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def sanitize_filename(name: str) -> str:
    name = _ILLEGAL_CHARS.sub("_", name).strip(" .")
    return name or "Unknown"


def build_output_path(ncm: NcmFile, source: Path) -> Path:
    if ncm.music_name:
        stem = f"{', '.join(ncm.artists) if ncm.artists else '未知歌手'} - {ncm.music_name}"
    else:
        stem = source.stem
    return source.parent / f"{sanitize_filename(stem)}.{ncm.audio_format}"


def ask_overwrite(path: Path) -> str:
    """询问是否覆盖已存在的输出文件，返回 'y' / 'n' / 'a'。"""
    print(f"    输出文件已存在：{path.name}")
    while True:
        try:
            ans = input("    是否覆盖？[y=覆盖 / n=跳过 / a=本次全部覆盖]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            return "n"
        if ans in ("y", "yes", "是"):
            return "y"
        if ans in ("n", "no", "否"):
            return "n"
        if ans == "a":
            return "a"


def format_duration(ms: int) -> str:
    if ms <= 0:
        return "--:--"
    total_sec = round(ms / 1000)
    m, s = divmod(total_sec, 60)
    return f"{m}:{s:02d}"


# ---------------------------------------------------------------------------
# 单文件处理
# ---------------------------------------------------------------------------


def process_file(source: Path, args, state: dict) -> Optional[Path]:
    """处理一个 ncm 文件。成功返回输出路径，跳过/失败返回 None。"""

    state["done"] += 1
    idx = state["done"]
    total = state["total"]
    print(f"\n[{idx}/{total}] {source.name}")

    if source.suffix.lower() != ".ncm":
        # 非 NCM：尝试 163 key 增强（网易云客户端直接下载的 mp3/flac 彩蛋）
        if source.suffix.lower() in (".mp3", ".flac"):
            return process_enrich(source, args, state)
        print("    [错误] 不是 .ncm 文件，已跳过（拖入的应是网易云音乐下载的 NCM 文件）")
        state["failed"].append((source.name, "格式不对（不是 .ncm 文件）"))
        return None

    try:
        ncm = NcmFile(source).decrypt()
    except NCMError as e:
        print(f"    [错误] {e}")
        state["failed"].append((source.name, str(e)))
        return None
    except Exception as e:  # 兜底：任何未预料的异常都不应中断批处理
        print(f"    [错误] 解密时发生未预期的异常：{type(e).__name__}: {e}")
        state["failed"].append((source.name, f"未预期异常 {type(e).__name__}"))
        return None

    if not ncm.has_metadata:
        print("    [警告] 该文件没有元数据，将不写入标签，文件名沿用原文件名")

    # 计算输出路径并处理重名（先确认覆盖再联网，避免白费网络请求）
    try:
        output = build_output_path(ncm, source)
    except NCMError as e:
        print(f"    [错误] {e}")
        state["failed"].append((source.name, str(e)))
        return None

    if output.exists():
        if args.yes or state["overwrite_all"]:
            reason = "--yes" if args.yes else "你选择的“全部覆盖”"
            print(f"    [提示] 输出文件已存在，{reason} 直接覆盖：{output.name}")
        else:
            choice = ask_overwrite(output)
            if choice == "a":
                state["overwrite_all"] = True
            elif choice == "n":
                print("    已跳过该文件")
                state["skipped"].append(source.name)
                return None

    # 选择封面（网络高清优先，失败回退内嵌）
    cover = select_cover(ncm)

    try:
        output.write_bytes(ncm.audio_data)
    except OSError as e:
        print(f"    [错误] 写入输出文件失败：{e}")
        state["failed"].append((source.name, f"写入失败：{e}"))
        return None

    # 抓取专辑发行时间（失败留空，不影响出片）
    release_date = ""
    if ncm.album_id:
        print(f"    正在获取专辑发行时间（albumId={ncm.album_id}）...")
        release_date = fetch_release_date(ncm.album_id)
    else:
        print("    [提示] 元数据中没有 albumId，发行时间留空")

    # 写标签（失败不丢弃音频，仅警告）
    try:
        write_tags(output, ncm, cover, release_date, args.embed_metadata)
        tags_note = "标签已写入"
    except Exception as e:
        print(f"    [警告] 写入标签失败（音频本身已保存）：{type(e).__name__}: {e}")
        tags_note = "标签写入失败"

    # 可选导出
    if args.dump_metadata and ncm.has_metadata:
        try:
            meta_path = output.with_suffix(".json")
            meta_path.write_text(
                json.dumps(ncm.metadata, ensure_ascii=False, indent=4), "utf8")
            print(f"    元数据已导出：{meta_path.name}")
        except OSError as e:
            print(f"    [警告] 导出元数据失败：{e}")

    if args.dump_cover and cover:
        try:
            kind = image_type(cover) or "img"
            cover_path = output.with_suffix(f".{kind}")
            cover_path.write_bytes(cover)
            print(f"    封面已导出：{cover_path.name}")
        except OSError as e:
            print(f"    [警告] 导出封面失败：{e}")

    # 溯源标签汇总
    print_trace_line(ncm, args)

    br = f"{ncm.bitrate // 1000} kbps" if ncm.bitrate else "未知码率"
    dur = format_duration(ncm.duration_ms)
    print(f"    [成功] {output.name}（{output.suffix[1:].upper()} {br}，时长 {dur}，{tags_note}）")
    state["succeeded"].append(source.name)
    return output


def process_enrich(source: Path, args, state: dict) -> Optional[Path]:
    """增强模式：从已解密音乐的内嵌 163 key 提取元数据，原地补全标签。

    音频数据不改动，文件名不变。
    """
    try:
        emf = EnrichedFile(source)
    except No163Key:
        print("    [错误] 不是 .ncm 文件，也未找到可解密的 163 key 元数据（普通音频不做增强）")
        state["failed"].append((source.name, "无 163 key 元数据"))
        return None
    except Exception as e:
        print(f"    [错误] 读取音频标签失败：{type(e).__name__}: {e}")
        state["failed"].append((source.name, f"读取标签失败 {type(e).__name__}"))
        return None

    print("    [增强] 检测到网易云 163 key 元数据，原地补全标签（音频数据不会改动）")

    cover = select_cover(emf)

    release_date = ""
    if emf.album_id:
        print(f"    正在获取专辑发行时间（albumId={emf.album_id}）...")
        release_date = fetch_release_date(emf.album_id)
    else:
        print("    [提示] 元数据中没有 albumId，发行时间留空")

    try:
        write_tags(source, emf, cover, release_date, args.embed_metadata)
        tags_note = "标签已原地补全"
    except Exception as e:
        print(f"    [警告] 写入标签失败（音频本身未改动）：{type(e).__name__}: {e}")
        tags_note = "标签写入失败"

    if args.dump_metadata:
        try:
            meta_path = source.with_suffix(".json")
            meta_path.write_text(
                json.dumps(emf.metadata, ensure_ascii=False, indent=4), "utf8")
            print(f"    元数据已导出：{meta_path.name}")
        except OSError as e:
            print(f"    [警告] 导出元数据失败：{e}")

    if args.dump_cover and cover:
        try:
            kind = image_type(cover) or "img"
            cover_path = source.with_suffix(f".{kind}")
            cover_path.write_bytes(cover)
            print(f"    封面已导出：{cover_path.name}")
        except OSError as e:
            print(f"    [警告] 导出封面失败：{e}")

    print_trace_line(emf, args)

    br = f"{emf.bitrate // 1000} kbps" if emf.bitrate else "未知码率"
    dur = format_duration(emf.duration_ms)
    print(f"    [成功] {source.name}（{br}，时长 {dur}，{tags_note}）")
    state["succeeded"].append(source.name)
    return source


# ---------------------------------------------------------------------------
# 命令行入口
# ---------------------------------------------------------------------------


def collect_files(paths: List[str]) -> List[Path]:
    """把命令行参数展开成待处理的 .ncm 文件列表（去重、保持顺序）。"""
    result: List[Path] = []
    seen = set()
    for item in paths:
        p = Path(item)
        if p.is_dir():
            files = sorted(p.glob("*.ncm"))
            if not files:
                print(f"[提示] 文件夹里没有 .ncm 文件：{p}")
            for f in files:
                key = str(f.resolve()).lower()
                if key not in seen:
                    seen.add(key)
                    result.append(f)
        else:
            key = str(p.resolve()).lower()
            if key not in seen:
                seen.add(key)
                result.append(p)
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ncmdump-plus",
        description="ncmdump-plus：网易云音乐 NCM 文件解密工具（拖拽 .ncm 文件到本脚本上即可解密到原目录）",
        epilog="直接把 .ncm 文件或文件夹拖到本文件上即可使用，无需任何参数。",
    )
    parser.add_argument("files", nargs="*", help="要解密的 .ncm 文件或文件夹（可多个）")
    parser.add_argument("--dump-metadata", action="store_true", help="同时导出元数据 JSON 文件")
    parser.add_argument("--embed-metadata", action="store_true", help="把完整元数据 JSON 存档嵌入音频标签（MP3: GEOB / FLAC: NETEASE_METADATA），默认不写入")
    parser.add_argument("--dump-cover", action="store_true", help="同时导出封面图片文件")
    parser.add_argument("-y", "--yes", action="store_true", help="输出文件重名时直接覆盖，不询问")
    parser.add_argument("--no-pause", action="store_true", help="结束时不要等待回车（供脚本调用）")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    setup_console()
    parser = build_parser()
    args = parser.parse_args(argv)

    print(f"ncmdump-plus v{__version__}  ·  基于 ww-rm/ncmdump-py 二次开发")

    paths = args.files
    if not paths:
        # 双击运行：处理脚本所在目录的全部 .ncm
        script_dir = Path(__file__).resolve().parent
        paths = [str(script_dir)]

    files = collect_files(paths)
    if not files:
        parser.print_help()
        print("\n[提示] 没有找到任何 .ncm 文件。把 NCM 文件拖到本脚本上，或放到脚本同目录后双击运行。")
        return 2

    print(f"共找到 {len(files)} 个待处理文件")

    state = {
        "total": len(files),
        "done": 0,
        "overwrite_all": False,
        "succeeded": [],
        "skipped": [],
        "failed": [],
    }

    for f in files:
        if not f.exists():
            print(f"\n[{state['done'] + 1}/{state['total']}] {f}")
            print("    [错误] 文件不存在，已跳过")
            state["done"] += 1
            state["failed"].append((str(f), "文件不存在"))
            continue
        if f.is_dir():
            continue  # collect_files 已展开，不会出现
        process_file(f, args, state)

    # 汇总
    print("\n" + "=" * 60)
    print(f"处理完成：成功 {len(state['succeeded'])} 个，"
          f"跳过 {len(state['skipped'])} 个，失败 {len(state['failed'])} 个")
    for name, reason in state["failed"]:
        print(f"  ✗ {name} —— {reason}")
    for name in state["skipped"]:
        print(f"  - {name} —— 重名跳过")
    print("=" * 60)

    if not args.no_pause:
        try:
            input("\n按回车键退出...")
        except (EOFError, KeyboardInterrupt):
            pass

    return 0 if not state["failed"] else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n已取消。")
        sys.exit(130)

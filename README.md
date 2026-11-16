# ncmdump-plus

网易云音乐 NCM 格式解密工具（单文件版）。拖入 `.ncm` 文件即可解密为 MP3 / FLAC，自动补全标签、高清封面与专辑发行时间。

> 本项目基于 [ww-rm/ncmdump-py](https://github.com/ww-rm/ncmdump-py) 二次开发，感谢原作者 [ww-rm](https://github.com/ww-rm) 的工作。
> 解密核心逻辑来自原项目（MIT 协议），在此之上新增了封面高清优选与专辑发行时间写入等功能。

## 功能特性

- **NCM 解密**：解密为 MP3 / FLAC（按音频魔数自动判别格式），解密后文件与网易云音乐客户端下载的原始音频一致
- **高清封面优选**：优先从网易云 CDN 拉取元数据中的 `albumPic` 网络封面，与 NCM 内嵌封面**按分辨率比较**，仅当网络封面分辨率更高时才使用网络封面，否则保留内嵌封面
- **专辑发行时间**：通过 `albumId` 从网易云官方接口抓取专辑发行日期，写入音频标签（MP3 写入 TDRC / FLAC 写入 DATE），如《认了吧》→ `2007-04-24`
- **标签补全**：标题 / 歌手 / 专辑 / 专辑歌手 / 封面
- **溯源与存档标签**：把网易云的 ID、链接、别名、翻译名等写入自定义标签，可随时追溯到原曲/歌手/专辑/MV；完整原始元数据 JSON 也存档进标签（见下表）
- **单文件即用**：整个工具只有一个 `ncmdump_plus.py`，仅依赖 `mutagen` 一个第三方库（AES 解密为内置纯 Python 实现，无需 pycryptodome）
- **健壮的报错处理**：格式不对、文件损坏、元数据缺失、网络失败等均逐文件报错并继续批处理；封面抓取失败回退内嵌封面，发行时间抓取失败留空，不影响出片

## 使用方法

### 拖拽使用（推荐）

直接把一个或多个 `.ncm` 文件（或包含 `.ncm` 的文件夹）拖到 `ncmdump_plus.py` 文件图标上，即可解密到歌曲所在目录，无需确认。也可以直接双击运行脚本，处理脚本所在目录下的全部 `.ncm` 文件。

### 命令行

```bash
python ncmdump_plus.py [文件/文件夹 ...] [选项]
```

| 参数 | 说明 |
| --- | --- |
| `files` | 要解密的 `.ncm` 文件或文件夹（可多个；省略时处理脚本所在目录） |
| `--dump-metadata` | 同时导出元数据 JSON 文件 |
| `--dump-cover` | 同时导出封面图片文件 |
| `-y, --yes` | 输出文件重名时直接覆盖，不询问 |
| `--no-pause` | 结束后不等待回车（供脚本调用） |

输出文件重名时会询问：`y` 覆盖 / `n` 跳过 / `a` 本次全部覆盖。

### 输出示例

```
[1/2] Porter Robinson - Russian Roulette.ncm
    正在从网易云 CDN 获取网络封面 ...
    封面：网络 3756×3756 优于内嵌 640×640，采用网络高清封面
    正在获取专辑发行时间（albumId=243159109）...
    发行时间：2024-07-26（通道1）
    [成功] Porter Robinson - Russian Roulette.flac（FLAC 999 kbps，时长 6:29，标签已写入）
```

## 安装依赖

需要 Python 3.8+：

```bash
pip install mutagen
```

## 写入的网易云溯源标签

除了标题/歌手/专辑/日期/封面等标准标签外，还会写入以下自定义标签（带统一命名前缀，不与任何标准标签冲突；某项无值时跳过）：

| 内容 | MP3 (ID3) | FLAC (Vorbis) | 值示例 |
| --- | --- | --- | --- |
| 歌曲 ID | TXXX `NetEase Song Id` | `NETEASE_SONGID` | `65549` |
| 歌曲页链接 | WXXX `NetEase Song Page` | `NETEASE_SONGURL` | `https://music.163.com/song?id=65549` |
| 歌手 ID | TXXX `NetEase Artist Ids` | `NETEASE_ARTISTIDS` | `2116`（多歌手逗号连接） |
| 专辑 ID | TXXX `NetEase Album Id` | `NETEASE_ALBUMID` | `6434` |
| MV ID | TXXX `NetEase MV Id` | `NETEASE_MVID` | 无 MV 时不写 |
| 封面原始 URL | TXXX `NetEase Album Pic` | `NETEASE_ALBUMPIC` | `https://p4.music.126.net/...` |
| 别名（alias） | TXXX `NetEase Alias` | `NETEASE_ALIAS` | 多值 ` / ` 连接 |
| 翻译名（transNames） | TIT3 副标题 + TXXX `NetEase Trans Names` | `NETEASE_TRANSNAMES` | 多值 ` / ` 连接 |
| 完整元数据存档 | GEOB `NetEase raw metadata` | `NETEASE_METADATA` | 单行紧凑 JSON |

> 说明：`musicName`/`album`/`bitrate`/`duration`/`format` 不重复写入——它们已经在标准标签里，或可直接从音频文件本身测出；`albumPicDocId` 包含在 `albumPic` 的 URL 中。整包 JSON 存档用于无损保留其余字段（如 `mp3DocId`、`flag`、`fee`、`volumeDelta` 等）。

## Roadmap

- [ ] 打包为 Windows exe（无需安装 Python 即可拖拽使用）
- [ ] 跨平台可执行文件（macOS / Linux）预留

## 许可

[MIT License](LICENSE)。原始解密实现版权 (c) 2023 [ww-rm](https://github.com/ww-rm)，本项目修改部分版权 (c) 2026 colorful-pizza。

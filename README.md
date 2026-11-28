# ncmdump-plus

网易云音乐 NCM 格式解密工具（单文件版）。拖入 `.ncm` 文件即可解密为 MP3 / FLAC，自动补全标签、高清封面与专辑发行时间。

> 本项目基于 [ww-rm/ncmdump-py](https://github.com/ww-rm/ncmdump-py) 二次开发，感谢原作者 [ww-rm](https://github.com/ww-rm) 的工作。
> 解密核心逻辑来自原项目（MIT 协议），在此之上新增了封面高清优选与专辑发行时间写入等功能。

## 功能特性

- **NCM 解密**：解密为 MP3 / FLAC（按音频魔数自动判别格式），解密后文件与网易云音乐客户端下载的原始音频一致
- **高清封面优选**：优先从网易云 CDN 拉取元数据中的 `albumPic` 网络封面，与 NCM 内嵌封面**按分辨率比较**，仅当网络封面分辨率更高时才使用网络封面，否则保留内嵌封面
- **专辑发行时间**：通过 `albumId` 从网易云官方接口抓取专辑发行日期，写入音频标签（MP3 写入 TDRC / FLAC 写入 DATE），如《认了吧》→ `2007-04-24`
- **标签补全**：标题 / 歌手 / 专辑 / 专辑歌手 / 封面
- **溯源与存档标签**：把网易云的 ID、链接、别名、翻译名等写入自定义标签，可随时追溯到原曲/歌手/专辑/MV；完整原始元数据 JSON 可选存档进标签（`--embed-metadata` 开启，见下表）
- **单文件即用**：整个工具只有一个 `ncmdump_plus.py`，仅依赖 `mutagen` 一个第三方库（AES 解密为内置纯 Python 实现，无需 pycryptodome）
- **163 key 增强（彩蛋）**：拖入网易云客户端**直接下载**的 MP3/FLAC（非 NCM，标签里内嵌加密的 163 key 元数据）时，自动识别并原地补全标签——高清封面、完整发行日期、溯源字段，**音频数据一个字节不动**（详见下文）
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
| `--embed-metadata` | 把完整元数据 JSON 存档嵌入音频标签（默认不写入） |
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

## 163 key 增强（彩蛋）

网易云客户端直接下载的音乐（.mp3 / .flac，非 NCM 格式）标签里内嵌着一段加密的 `163 key(Don't modify):...` 元数据——它与 NCM 文件里的元数据段是同一加密体系。把这类文件拖到本脚本上，会自动识别并**原地补全标签**：

- 从 163 key 提取网易云官方元数据（歌曲/歌手/专辑 ID 等），重写标题、歌手、专辑等标准标签
- 抓取专辑完整发行日期（下载文件自带的日期标签可能缺失或只有年份，实测两种情况都存在：无日期帧 → `2023-06-12`；`2014` → `2014-03-16`）
- 封面同样走"网络高清优先"策略（仅当网络版分辨率更高才替换内嵌）
- 写入全部精选溯源字段（见下表）
- **安全承诺：音频数据一个字节不动**（逐字节校验过），只改标签；文件名保持原样
- 找不到 163 key 的普通音频文件不会被碰，按格式错误提示跳过

> 注意：MP3 文件里网易云通常写了两份 163 key（一份完整、一份截断），本工具会自动取能解密的那份。文件尾部原有的 ID3v1 尾签也原样保留。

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
| 完整元数据存档 | GEOB `NetEase raw metadata` | `NETEASE_METADATA` | 单行紧凑 JSON；**默认不写，需 `--embed-metadata`** |

> 说明：`musicName`/`album`/`bitrate`/`duration`/`format` 不重复写入——它们已经在标准标签里，或可直接从音频文件本身测出；`albumPicDocId` 包含在 `albumPic` 的 URL 中。整包 JSON 存档（`--embed-metadata`）用于无损保留其余字段（如 `mp3DocId`、`fee`、`volumeDelta`、`privilege` 等）。

## 附：NCM 元数据字段解析笔记

对新版客户端导出的元数据中部分字段的实测与考证（不写入专用标签，仅随整包 JSON 存档）：

### `fee` —— 付费类型（位标志，可按位组合）

| 值 | 含义 |
| --- | --- |
| 0 | 免费歌曲 |
| 1 | VIP 歌曲（非 VIP 只能试听） |
| 4 | 需购买数字专辑 |
| 8 | 非会员可免费听低音质 |

来源为社区逆向共识（[NeteaseCloudMusicApi](https://github.com/Binaryify/NeteaseCloudMusicApi)），非官方文档。

### `volumeDelta` —— 响度均衡补偿量（dB）

服务端按 EBU R128 / LUFS 标准测量歌曲综合响度后，算出的播放衰减量：**客户端开启"音量均衡"时按此值调整音量，使所有歌曲趋近统一的基准响度**。负值 = 衰减（歌曲比基准响），正值 = 增益。

本项目实测（ffmpeg `loudnorm` EBU R128 综合响度）验证了基准值：

| 歌曲 | 实测综合响度 | volumeDelta | 相加结果 |
| --- | --- | --- | --- |
| 恋のうた | -9.8 LUFS | -8.1963 | ≈ **-18.0 LUFS** |
| かたおもい | -10.6 LUFS | -7.4376 | ≈ **-18.0 LUFS** |

即**网易云的响度均衡基准为 -18 LUFS**（比 Spotify / YouTube 的 -14 LUFS 更安静）。类似 YouTube 数据统计中的 "Normalized: xx%"。

### `privilege.flag` —— 权限位标志（内部字段）

旧版客户端为顶层 `flag`，新版移入 `privilege.flag`。本项目 4 个测试样例的观测值：

| 歌曲 | flag | 置位 |
| --- | --- | --- |
| 陈奕迅《月球上的人》(旧版 JSON) | 4 | bit2 |
| Porter Robinson《Russian Roulette》(旧版 JSON) | 261 | bit0, bit2, bit8 |
| 《恋のうた》《かたおもい》(新版 JSON) | 3637508 | bit2, bit8, bit15, bit16, bit17, bit18, bit20, bit21 |

社区仅有非权威解读：bit2 ≈ 可播放、bit8 ≈ 会员曲相关（与样例 `fee=1` 吻合），其余位含义未知。如需权威解读建议查阅 [NeteaseCloudMusicApi](https://github.com/Binaryify/NeteaseCloudMusicApi) 的 `check_music.js` 等源码。

## Roadmap

- [ ] 打包为 Windows exe（无需安装 Python 即可拖拽使用）
- [ ] 跨平台可执行文件（macOS / Linux）预留

## 许可

[MIT License](LICENSE)。原始解密实现版权 (c) 2023 [ww-rm](https://github.com/ww-rm)，本项目修改部分版权 (c) 2026 colorful-pizza。

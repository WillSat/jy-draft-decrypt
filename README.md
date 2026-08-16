# jy-draft-decrypt · 剪映草稿解密与音频批量导出

> 逆向分析并调用剪映（Mac 版 11.2.0）自带的 `libvideoeditor.dylib`，
> 解密被加密的草稿文件（`draft_info.json` / `draft_meta_info.json`），
> 并给出一个真实场景应用：**把草稿里分割成 263 段的音频批量导出**。

---

## 目录

- [1. 背景与问题](#1-背景与问题)
- [2. 加密方案分析（思路过程）](#2-加密方案分析思路过程)
- [3. 解决方案：调用剪映自带的解密函数](#3-解决方案调用剪映自带的解密函数)
- [4. 关键细节与踩坑](#4-关键细节与踩坑)
- [5. 时间线解析与音频批量导出](#5-时间线解析与音频批量导出)
- [6. 实测验证结果](#6-实测验证结果)
- [7. 快速开始](#7-快速开始)
- [8. 项目结构](#8-项目结构)
- [9. 注意事项与免责声明](#9-注意事项与免责声明)
- [10. 参考资料](#10-参考资料)

---

## 1. 背景与问题

用户有一个剪映草稿：一段 meme 音效合集音频（源文件约 491 秒）被**分割成了 263 段**放在时间线上。
剪映界面**没有"批量导出分割音频"功能**，手动导出 263 次不可行。

想要批量导出，就必须读取草稿里的时间线数据。但剪映 Mac 版（6.0 之后，
实测 11.2.0）会把草稿的核心 JSON 文件**加密保存**：

```
draft_info.json        ← 时间线主文件（已加密）
draft_meta_info.json   ← 媒体池登记（已加密）
```

直接打开文件，看到的不是 JSON，而是像这样的一串文本：

```
c503bID164BVS4kVGPy4bff7ShYeUYTaOb6deWtD9B09vo13C5BESy8ipnlEIH3TIoIFHa4WIEAVhA...
```

所以第一步是**搞清楚这个加密格式**。

---

## 2. 加密方案分析（思路过程）

### 2.1 观察：整个文件是 base64

- 把文件按 base64 解码：`len(解码后) = 1,055,363` 字节。
- 反推编码长度：`ceil(1055363/3)*4 = 1,407,152` 字节，**正好等于文件大小**。
- 结论：**文件本身就是一整段 base64 文本**，开头的 `c503bID` 并不是魔数，
  只是 base64 文本恰好以这几个字符开头（对应密文首字节 `73 9d 37 6c ...`）。

### 2.2 观察：密文特征

- 解码后的数据**高熵**（`73 9d 37 6c 80 f5 eb 80 55 4b 89 15 ...`），是密文。
- 文件末尾**没有 PKCS#7 填充特征**（最后 16 字节仍是高熵）。
- 同一明文的两次保存（`.backup/*.bak` 与 `draft_info.json`）密文**完全相同**
  → 加密是**确定性的**（固定 IV 的 AEAD/流密码，或由明文派生 IV）。
- 这些特征指向：**认证加密（AEAD，如 AES-GCM）**，符合社区对
  `jianying_draft_encrypt_v2` 方案的描述。

### 2.3 找到实现：App 自带解密库

硬猜算法不可靠，走"**顺着 App 自己的读取流程找实现**"的路线（与 Windows
端开源工具 [jy-draftc](https://github.com/wenshui330/jy-draftc) 同一思路）：

```
/Applications/VideoFusion-macOS.app/Contents/Frameworks/
├── libvideoeditor.dylib   ← 草稿读写 + 加密解密都在这里
└── libvecryptor.dylib     ← 媒体文件（视频/音频素材）的 XOR 加密，与草稿无关
```

用 `nm -gU` 查看导出符号，找到了与 Windows `videoeditor.dll` **完全同名**的 API：

```
lvve::EncryptUtils::decrypt(std::string const&, std::string const&, bool&)
lvve::EncryptUtils::encrypt(std::string const&)
lvve::EncryptUtils::enable(bool)
lvve::EncryptUtils::isFileEncrypted(char const*)
lvve::EncryptUtils::maybeEncrypted(std::string_view const&)
lvve::VESDKModule::SetCryptorKeyDelegate(std::function<...>)
draft_store::DraftStoreManager::draftEncryptEnable()
```

`libvideoeditor.dylib` 里还能搜到字符串 `jianying_draft_encrypt_v2`、
`crypto_key_store.dat` —— 实锤这就是草稿加密实现。

### 2.4 反汇编确认流程

反汇编 `decrypt` 的实现（arm64）：

```
thunk: mov x0,x1; mov x1,x2; mov x2,x3; b 0x32f58c8   ; 丢弃 this
real:  检查首 5 字符是否含 '{'（判断是否已是明文 JSON）
       w23 = find('{') != npos
       bool* = !w23                    ← 布尔输出 = "是否密文"
       if (w23) out = input            ← 明文直接返回
       else     out = decryptImpl(...) ← 走 CryptoPP 认证解密
```

`decryptImpl`（0x32f5a64）里用的是 **CryptoPP**：

- `CryptoPP::AuthenticatedDecryptionFilter`（认证解密，GCM 一类）
- `CryptoPP::Base64Decoder`（密文先 base64 解码再解密）
- 密钥由 `SetCryptorKeyDelegate` 注入；Windows 工具实测**不注入、
  传 `"{}"` 也能用内置默认密钥**，Mac 同样如此（见 §4 的坑）。

---

## 3. 解决方案：调用剪映自带的解密函数

核心就是一小段 C++：`dlopen` 剪映的 dylib，按 mangled 符号找到
`lvve::EncryptUtils::decrypt`，把整个加密文件内容 + `"{}"` 传进去，拿到明文。

```cpp
typedef std::string (*DecryptFn)(const std::string &, const std::string &, bool &);
void *h = dlopen("/Applications/VideoFusion-macOS.app/Contents/Frameworks/"
                 "libvideoeditor.dylib", RTLD_NOW | RTLD_LOCAL);
DecryptFn decrypt = reinterpret_cast<DecryptFn>(
    dlsym(h, "_ZN4lvve12EncryptUtils7decryptERKNSt3__112basic_string"
             "IcNS1_11char_traitsIcEENS1_9allocatorIcEEEES9_Rb"));
std::string json = decrypt("{}", encrypted_file_content, ok);
```

完整可编译源码见 [`tools/jydec.cpp`](tools/jydec.cpp)。

**解密后的 `draft_info.json` 开头长这样：**

```json
{"canvas_config":{"background":null,"height":478,"ratio":"original","width":854},
 "duration":491400000, "fps":30.0,
 "materials":{...}, "tracks":[...], ...}
```

---

## 4. 关键细节与踩坑

| # | 坑 | 说明与解决办法 |
|---|----|----------------|
| 1 | **参数顺序是反的** | 第一次调用写成 `decrypt(data, "{}", ok)`，返回 `"{}"`（把 key 当明文返回了）。**正确顺序是 `decrypt(key, data, ok)`**。 |
| 2 | **stdout 有初始化日志** | dylib 会打印 `V bytenn espresso version: ...` 到 stdout，解密结果混在后面。从**第一个 `{` 起截取**即可。 |
| 3 | **`maybeEncrypted`/`isFileEncrypted` 返回 0** | 是误导性的启发式（只查首字符是否数字等），**不代表文件不可解**。别被带偏。 |
| 4 | **`decryptFileBytes` 是 stub** | 新版里这些文件级 API 直接 `ret -1`，只剩内存级字符串 API 可用。 |
| 5 | **`crypto_key_store.dat` 找不到** | 密钥库在 App 沙盒容器 `~/Library/Containers/com.lemon.lvpro/Data/` 内，被 macOS TCC 挡住（`Operation not permitted`）。**但解自己的草稿不需要它**——传 `"{}"` 走内置默认密钥即可（与 Windows 端 jy-draftc 一致）。 |
| 6 | **dylib 依赖解析** | `libvideoeditor.dylib` 的依赖全是 `@rpath/...`，运行前必须 `export DYLD_LIBRARY_PATH="<剪映>/Contents/Frameworks"`。 |
| 7 | **架构匹配** | dylib 是 arm64，工具需 `-arch arm64` 编译（Apple Silicon）。 |
| 8 | **TCC/沙盒** | 读 App 容器需要"完全磁盘访问"权限，绕不开；好在我们的方案根本不需要读容器。 |

---

## 5. 时间线解析与音频批量导出

解密出明文后，数据结构非常规整：

```
materials.audios[]        # 素材池：id → path / duration（微秒）
tracks[]                  # 时间线：video 轨道 + audio 轨道
  └ audio.segments[]      # 263 个片段
      ├ material_id       # 引用素材
      ├ source_timerange  # {start, duration} 源文件中的区间（微秒）
      ├ target_timerange  # 时间线上的位置（微秒）
      ├ speed / volume    # 播放速度 / 音量
```

本项目的 263 个片段全部 `speed=1.0`、`source_timerange == target_timerange`，
即**源文件的连续切片，总覆盖正好等于源文件时长（491.4s），无缝隙**。

导出方案：对每个片段执行

```bash
ffmpeg -v error -ss <start_sec> -i <源文件> -t <dur_sec> -vn -c:a copy -y 001.m4a
```

- `-c:a copy`：源是 AAC，m4a 容器直接拷贝，**零重编码、秒级完成**；
- AAC 帧对齐导致 ±20ms 误差，对音效素材无影响；
- 产物：`001.m4a … 263.m4a` + `segments.csv` 清单（含每个片段的起止时间）。

脚本见 [`export_audio_segments.py`](export_audio_segments.py)，它会自动完成
"解密 → 解析 → 批量导出"全流程。

---

## 6. 实测验证结果

| 项目 | 结果 |
|------|------|
| 环境 | macOS（Apple Silicon），剪映专业版 11.2.0（`VideoFusion-macOS.app`） |
| 草稿 | 本地草稿（真实草稿，已匿名），音频片段 263 个 |
| 解密 | `draft_info.json`（1.4MB 密文 → 1.05MB 明文 JSON）、`draft_meta_info.json` 均成功 |
| 导出 | **263/263 成功**，0 失败 |
| 覆盖率 | 片段总时长 = 源文件时长（491.4s），无空隙 |
| 音质 | AAC 44.1kHz 立体声，`-c:a copy` 无损切割 |
| 时长精度 | 与草稿记录一致（AAC 帧对齐偏差 ≤ 20ms） |

---

## 7. 快速开始

### 7.1 解密工具（jydec）

```bash
# 编译（Apple Silicon）
cd tools && ./build.sh

# 解密草稿
DYLD_LIBRARY_PATH="/Applications/VideoFusion-macOS.app/Contents/Frameworks" \
  ./jydec <加密的draft_info.json> <输出.json>
```

### 7.2 批量导出音频

```bash
# 需要 ffmpeg（brew install ffmpeg）
python3 export_audio_segments.py \
  "/Users/<你>/Movies/JianyingPro/User Data/Projects/com.lveditor.draft/<草稿名>" \
  "/Users/<你>/Movies/导出音频"

# 修改脚本顶部 OUT_EXT 可在 m4a / mp3 / wav 间切换
```

### 7.3 命令行参数

```
jydec <input.json> <output.json> [key]     # key 默认 "{}"
环境变量: VE_DYLIB 覆盖 dylib 路径
```

---

## 8. 项目结构

```
jy-draft-decrypt/
├── README.md                    # 本文档：思路 + 解决方案
├── LICENSE                      # MIT
├── export_audio_segments.py     # 批量导出脚本（解密→解析→ffmpeg）
└── tools/
    ├── jydec.cpp                # 解密工具源码（dlopen 剪映 dylib）
    └── build.sh                 # 编译脚本
```

---

## 9. 注意事项与免责声明

- **仅限学习与个人数据管理**。请遵守剪映用户协议与当地法律，勿用于规避付费
  功能或分发他人的加密内容。
- 解密算法是社区逆向的（方案名 `jianying_draft_encrypt_v2`），**可能随剪映
  版本更新而失效**；实测版本为 Mac 11.2.0。
- 剪映草稿的 `platform` 字段含本机设备指纹（device_id 等），**不要把解密后
  的草稿直接分发给他人**。
- 本仓库不包含剪映的任何专有代码，只包含"调用其导出 API"的胶水代码。

---

## 10. 参考资料

- [jy-draftc（Windows 端同类工具，思路来源）](https://github.com/wenshui330/jy-draftc)
- [LINUX DO 讨论帖：jy-draftc 与 Mac 版 dylib 的确认](https://linux.do/t/topic/2197235)
- [capcut-cli 对剪映加密方案的分析（决定不内置解密）](https://github.com/renezander030/capcut-cli/blob/master/docs/jianying-encryption.md)
- [video-shotcraft：Mac 剪映 11.x 草稿格式与加密的实测记录](https://github.com/Vincentwei1021/video-shotcraft)

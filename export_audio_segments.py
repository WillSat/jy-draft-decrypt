#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
剪映（Mac 11.x）草稿音频批量导出工具
====================================
功能：读取剪映草稿（draft_info.json，可能是加密的），解析时间线上所有音频片段，
      用 ffmpeg 把每个片段从源文件中按 source_timerange 切割导出。

解密原理：调用剪映自带的 libvideoeditor.dylib 中的
         lvve::EncryptUtils::decrypt(key, data, ok)，key 传 "{}" 使用内置默认密钥，
         与 Windows 端开源工具 jy-draftc 的做法一致。

用法：
    python3 export_audio_segments.py <草稿目录> [输出目录]

示例：
    python3 export_audio_segments.py \
        "/Users/<用户名>/Movies/JianyingPro/User Data/Projects/com.lveditor.draft/<草稿名>" \
        "/Users/<用户名>/Movies/导出音频"
"""
import csv
import json
import os
import subprocess
import sys

# ----------------------------------------------------------------------------
# 配置
# ----------------------------------------------------------------------------
# 剪映加密解密工具（调用 app 自带 dylib），先执行 tools/build.sh 编译
JYDEC_TOOL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools", "jydec")
# 剪映 App 的 dylib 位置
VE_DYLIB = "/Applications/VideoFusion-macOS.app/Contents/Frameworks/libvideoeditor.dylib"
# 输出音频格式: m4a (AAC copy 无损切割) / mp3 / wav
OUT_EXT = "m4a"
# ffmpeg 切割参数（按需修改）
FFMPEG_ARGS_BEFORE_INPUT = ["-ss", "{start}"]      # 输入前 seek（快）
FFMPEG_CODEC_ARGS = {
    "m4a": ["-vn", "-c:a", "copy"],
    "mp3": ["-vn", "-c:a", "libmp3lame", "-b:a", "320k"],
    "wav": ["-vn", "-c:a", "pcm_s16le"],
}[OUT_EXT]
# ----------------------------------------------------------------------------


def run_decrypt(draft_json_path: str) -> str:
    """返回解密后的草稿 JSON 字符串；若已是明文则直接返回。"""
    env = dict(os.environ)
    env["DYLD_LIBRARY_PATH"] = os.path.dirname(VE_DYLIB)
    # 若无解密工具且文件是明文 JSON，直接读
    try:
        with open(draft_json_path, "r", encoding="utf-8") as f:
            txt = f.read()
        if txt.lstrip().startswith("{"):
            return txt
    except (UnicodeDecodeError, OSError):
        pass
    if not os.path.exists(JYDEC_TOOL):
        raise RuntimeError(
            f"缺少解密工具 {JYDEC_TOOL}，请先执行: cd tools && ./build.sh"
        )
    tmp_out = draft_json_path + ".decoded.tmp.json"
    proc = subprocess.run(
        [JYDEC_TOOL, draft_json_path, tmp_out],
        capture_output=True, env=env, timeout=120,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"解密失败 rc={proc.returncode} stderr={proc.stderr[:300]!r}"
        )
    with open(tmp_out, "r", encoding="utf-8") as f:
        txt = f.read()
    os.remove(tmp_out)
    return txt


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    draft_dir = sys.argv[1]
    out_dir = sys.argv[2] if len(sys.argv) > 2 else os.path.join(draft_dir, "exported_audio")

    draft_json_path = os.path.join(draft_dir, "draft_info.json")
    if not os.path.exists(draft_json_path):
        # 兼容 Windows 版命名
        draft_json_path = os.path.join(draft_dir, "draft_content.json")

    print(f"[1/3] 读取并解密草稿: {draft_json_path}")
    content = run_decrypt(draft_json_path)
    data = json.loads(content)

    print(f"[2/3] 解析时间线")
    materials = data["materials"]
    audios = {a["id"]: a for a in materials.get("audios", [])}
    tracks = [t for t in data.get("tracks", []) if t.get("type") == "audio"]
    if not tracks:
        print("未找到音频轨道！")
        sys.exit(2)

    segments = []
    for t in tracks:
        segments.extend(t.get("segments", []))
    segments.sort(key=lambda s: (s.get("target_timerange") or {}).get("start", 0))
    print(f"    音频片段总数: {len(segments)}")

    os.makedirs(out_dir, exist_ok=True)
    manifest = os.path.join(out_dir, "segments.csv")
    ndigits = len(str(len(segments)))

    print(f"[3/3] ffmpeg 批量导出到: {out_dir}")
    done, failed = 0, []
    with open(manifest, "w", newline="", encoding="utf-8") as cf:
        writer = csv.writer(cf)
        writer.writerow(["index", "out_file", "source_path", "start_sec", "duration_sec",
                         "source_start_us", "source_duration_us", "speed", "volume"])
        for i, seg in enumerate(segments, 1):
            mat = audios.get(seg.get("material_id"), {})
            src_path = mat.get("path", "")
            if not src_path or not os.path.exists(src_path):
                failed.append((i, f"素材不存在: {src_path}"))
                continue
            st = seg.get("source_timerange") or {}
            tt = seg.get("target_timerange") or {}
            start_us = st.get("start", tt.get("start", 0))
            dur_us = st.get("duration", tt.get("duration", 0))
            speed = seg.get("speed")
            if isinstance(speed, dict):
                speed = speed.get("speed", 1.0)
            speed = float(speed or 1.0)
            # 变速时源区间时长 = 目标时长 * speed（此处项目 speed 均为 1.0）
            if not dur_us:
                dur_us = int(tt.get("duration", 0) * speed)
            start_sec = start_us / 1e6
            dur_sec = dur_us / 1e6
            out_name = f"{i:0{ndigits}d}.{OUT_EXT}"
            out_path = os.path.join(out_dir, out_name)
            cmd = ["ffmpeg", "-v", "error", "-ss", f"{start_sec:.6f}",
                   "-i", src_path, "-t", f"{dur_sec:.6f}",
                   *FFMPEG_CODEC_ARGS, "-y", out_path]
            proc = subprocess.run(cmd, capture_output=True, text=True)
            if proc.returncode != 0:
                failed.append((i, proc.stderr[-300:]))
                continue
            writer.writerow([i, out_name, src_path, f"{start_sec:.6f}",
                             f"{dur_sec:.6f}", start_us, dur_us, speed,
                             (seg.get("volume") or 1.0)])
            done += 1
            if done % 50 == 0 or done == len(segments):
                print(f"    已导出 {done}/{len(segments)}")

    print(f"\n完成: 成功 {done} 个，失败 {len(failed)} 个")
    print(f"清单: {manifest}")
    for idx, msg in failed[:10]:
        print(f"  [{idx}] 失败: {msg}")
    if failed:
        sys.exit(3)


if __name__ == "__main__":
    main()

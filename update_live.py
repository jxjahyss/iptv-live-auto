#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
央视 + 影视直播源自动更新脚本
- 从多个公开维护的 IPTV 仓库拉取播放列表
- 按「央视」「影视」筛选并规范化频道名
- 并发测活，按响应速度排序，每频道保留多条备用线路
- 输出 live.m3u（通用 m3u）与 live.txt（TVBox/影视仓格式）

用法：python3 /workspace/update_live.py
"""

import concurrent.futures
import datetime
import os
import re
import sys
import time
import urllib.parse
from collections import defaultdict

import requests

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
M3U_OUT = os.path.join(BASE_DIR, "live.m3u")
TXT_OUT = os.path.join(BASE_DIR, "live.txt")

# 公开维护的上游列表（仅聚合公开免费流，不托管任何视频内容）
SOURCES = [
    "https://raw.githubusercontent.com/suxuang/myIPTV/main/ipv4.m3u",
    "https://raw.githubusercontent.com/Guovin/iptv-api/gd/output/ipv4/result.m3u",
    "https://raw.githubusercontent.com/gaotianliuyun/gao/master/list.txt",
    "https://iptv-org.github.io/iptv/countries/cn.m3u",
    "https://raw.githubusercontent.com/hujingguang/ChinaIPTV/main/cnTV1_ALL.m3u8",
    "https://raw.githubusercontent.com/hujingguang/ChinaIPTV/main/cnTV_AutoUpdate.m3u8",
    "https://raw.githubusercontent.com/Guovin/iptv-api/gd/output/ipv6/result.m3u",
    "https://raw.githubusercontent.com/Kevin2025-sys/IPTV-Free-24H/main/playlist.m3u",
    "https://raw.githubusercontent.com/qianxuntudou-ops/MyTVB-live-sources/main/output/channels.m3u8",
    "https://raw.githubusercontent.com/twh808/iptv-live/main/output/live.m3u",
    "https://raw.githubusercontent.com/suxuang/myIPTV/main/移动IPTV.m3u",
]

EPG_URL = "https://epg.51zmt.top:8000/e.xml"
TIMEOUT = (4, 6)          # (连接, 读取) 秒
MAX_WORKERS = 48
MAX_LINES_CCTV = 4        # 央视每频道最多保留线路数
MAX_LINES_MOVIE = 3       # 影视每频道最多保留线路数

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Linux; Android 12) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0 Mobile Safari/537.36",
    "Accept": "*/*",
}

CCTV_NAMES = {
    "CCTV1": "CCTV-1", "CCTV2": "CCTV-2", "CCTV3": "CCTV-3", "CCTV4": "CCTV-4",
    "CCTV5": "CCTV-5", "CCTV5+": "CCTV-5+", "CCTV6": "CCTV-6", "CCTV7": "CCTV-7",
    "CCTV8": "CCTV-8", "CCTV9": "CCTV-9", "CCTV10": "CCTV-10", "CCTV11": "CCTV-11",
    "CCTV12": "CCTV-12", "CCTV13": "CCTV-13", "CCTV14": "CCTV-14", "CCTV15": "CCTV-15",
    "CCTV16": "CCTV-16", "CCTV17": "CCTV-17",
}


def normalize_name(raw):
    """规范化频道名，便于跨源合并同类频道。"""
    s = raw.strip()
    # 去掉常见画质/清晰度后缀与括号说明
    s = re.sub(r"[\(（\[【][^\)）\]】]*[\)）\]】]", "", s)
    s = re.sub(r"(?i)\s*(4K|8K|1080P|720P|HD|SD|超清|高清|标清|蓝光|频道)\s*$", "", s)
    s = s.strip(" -_·•\t")
    m = re.match(r"(?i)^CCTV[\s\-_]*(\d{1,2})\s*(\+)?", s)
    if m:
        return "CCTV-" + m.group(1) + (m.group(2) or "")
    return s


def classify(name, group):
    """返回 '央视' / '影视' / None。排除付费、轮播广告等不合规或不稳分组。"""
    g = group or ""
    n = name or ""
    if any(k in g for k in ("付费", "春晚", "测试", "备用")):
        return None
    # 央视：CCTV 系列 / 央视 / CGTN / 中央广播电视总台
    if re.match(r"(?i)^CCTV-\d", n) or "央视" in n or "中央电视" in n or "CGTN" in n.upper():
        return "央视"
    if "央视" in g and "付费" not in g:
        return "央视"
    # 影视：电影、影视、剧场、电视剧、院线等公开频道
    if any(k in g for k in ("影视", "电影", "剧场", "电视剧", "院线")):
        return "影视"
    if any(k in n for k in ("电影", "影视", "剧场", "电视剧", "影院")):
        return "影视"
    return None


def parse_m3u(text):
    """解析标准 m3u 列表，返回 [(频道名, 分组, URL, logo)]。"""
    items = []
    cur_name = cur_group = cur_logo = ""
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("#EXTINF"):
            g = re.search(r'group-title="([^"]*)"', line)
            l = re.search(r'tvg-logo="([^"]*)"', line)
            cur_group = g.group(1) if g else ""
            cur_logo = l.group(1) if l else ""
            # #EXTINF 行内可能直接带 URL（少数源如此）
            tail = line.split(",", 1)[-1]
            if re.search(r"https?://", tail):
                parts = re.split(r"\s+", tail.strip())
                if len(parts) >= 2:
                    cur_name = parts[0]
                    items.append((cur_name, cur_group, parts[-1], cur_logo))
                    cur_name = ""
            else:
                cur_name = tail.strip()
        elif line.startswith("#"):
            m = re.search(r'group-title="([^"]*)"', line)
            if m:
                cur_group = m.group(1)
            continue
        elif re.match(r"https?://", line) and cur_name:
            items.append((cur_name, cur_group, line, cur_logo))
            cur_name = ""
    return items


def parse_txt(text):
    """解析 #genre# 格式的 txt 列表，返回 [(频道名, 分组, URL, logo)]。"""
    items = []
    group = ""
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.endswith("#genre#"):
            group = line.split("#genre#")[0].strip()
            continue
        if "," in line:
            name, url = line.rsplit(",", 1)
            name, url = name.strip(), url.strip()
            if re.match(r"https?://", url):
                items.append((name, group, url, ""))
    return items


def fetch_source(url):
    try:
        r = requests.get(url, headers=HEADERS, timeout=(8, 20))
        r.raise_for_status()
        r.encoding = r.apparent_encoding or "utf-8"
        text = r.text
        items = parse_txt(text) if url.lower().endswith(".txt") else parse_m3u(text)
        return url, items, None
    except Exception as e:
        return url, [], str(e)


def check_stream(url):
    """轻量探测流是否可用，返回 (可用, 延迟ms)。"""
    t0 = time.monotonic()
    try:
        with requests.get(url, headers=HEADERS, timeout=TIMEOUT, stream=True,
                          allow_redirects=True) as r:
            if not (200 <= r.status_code < 300):
                return False, 0
            ctype = (r.headers.get("Content-Type") or "").lower()
            if any(k in ctype for k in ("text/html", "image/", "json")):
                return False, 0
            chunk = b""
            for part in r.iter_content(chunk_size=1024):
                chunk += part
                if len(chunk) >= 2048:
                    break
            if not chunk:
                return False, 0
            head = chunk[:512].lstrip()
            if b"#EXTM3U" in chunk or b"#EXTINF" in chunk:
                pass  # 合法 m3u8
            elif head.startswith(b"\x47"):
                pass  # MPEG-TS
            elif b"<!DOCTYPE" in head.upper() or b"<html" in head.lower():
                return False, 0
            elif ctype and not any(k in ctype for k in ("mpegurl", "octet-stream", "video", "mp2t", "vnd.apple")):
                return False, 0
            delay = int((time.monotonic() - t0) * 1000)
            return True, delay
    except Exception:
        return False, 0


def main():
    started = datetime.datetime.now()
    print(f"[{started:%Y-%m-%d %H:%M:%S}] 开始拉取上游直播源...", flush=True)

    all_items = []
    ok_sources = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(SOURCES)) as pool:
        for url, items, err in pool.map(fetch_source, SOURCES):
            if err:
                print(f"  - 失败: {url} ({err})", flush=True)
            else:
                ok_sources += 1
                print(f"  + {url} -> {len(items)} 条", flush=True)
                all_items.extend(items)

    if ok_sources == 0:
        print("错误：所有上游源均拉取失败，保留原有文件不覆盖。", file=sys.stderr)
        return 1

    # 筛选、归类、去重
    candidates = {}  # (分类, 规范频道名) -> {url: (原始名, logo)}
    logos = {}
    for name, group, url, logo in all_items:
        cat = classify(name, group)
        if not cat or not re.match(r"https?://", url):
            continue
        key = (cat, normalize_name(name))
        if not key[1]:
            continue
        candidates.setdefault(key, {}).setdefault(url, (name, logo))
        if logo and not logos.get(key):
            logos[key] = logo

    unique_urls = sorted({u for d in candidates.values() for u in d})
    print(f"筛选得到 {len(candidates)} 个频道，{len(unique_urls)} 条待探测线路，开始并发测活...",
          flush=True)

    alive = {}  # url -> delay_ms
    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        for url, (ok, delay) in zip(unique_urls, pool.map(check_stream, unique_urls)):
            if ok:
                alive[url] = delay

    print(f"测活通过 {len(alive)}/{len(unique_urls)} 条线路。", flush=True)

    # 按分类、频道名整理，每频道按延迟保留备用线路
    result = defaultdict(list)
    for (cat, name), urlmap in sorted(candidates.items()):
        lines = sorted(((alive[u], u) for u in urlmap if u in alive), key=lambda x: x[0])
        limit = MAX_LINES_CCTV if cat == "央视" else MAX_LINES_MOVIE
        if lines:
            result[cat].append((name, lines[:limit], logos.get((cat, name), "")))

    total_channels = sum(len(v) for v in result.values())
    total_lines = sum(len(lines) for v in result.values() for _, lines, _ in v)
    if total_channels < 5:
        print("错误：可用频道过少，保留原有文件不覆盖。", file=sys.stderr)
        return 1

    ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    # 写 m3u
    tmp_m3u = M3U_OUT + ".tmp"
    with open(tmp_m3u, "w", encoding="utf-8") as f:
        f.write(f'#EXTM3U x-tvg-url="{EPG_URL}"\n')
        f.write(f"# 央视+影视直播源 | 更新时间: {ts} | 频道: {total_channels} | 线路: {total_lines}\n")
        for cat in ("央视", "影视"):
            for name, lines, logo in result.get(cat, []):
                for delay, url in lines:
                    logo_attr = f' tvg-logo="{logo}"' if logo else ""
                    f.write(f'#EXTINF:-1 tvg-name="{name}"{logo_attr} '
                            f'group-title="{cat}",{name}\n')
                    f.write(f"{url}\n")
    os.replace(tmp_m3u, M3U_OUT)

    # 写 TVBox/影视仓 txt
    tmp_txt = TXT_OUT + ".tmp"
    with open(tmp_txt, "w", encoding="utf-8") as f:
        for cat in ("央视", "影视"):
            f.write(f"{cat},#genre#\n")
            for name, lines, _ in result.get(cat, []):
                for _, url in lines:
                    f.write(f"{name},{url}\n")
    os.replace(tmp_txt, TXT_OUT)

    print(f"完成 [{ts}]：央视 {len(result.get('央视', []))} 个频道，"
          f"影视 {len(result.get('影视', []))} 个频道，共 {total_channels} 频道 / {total_lines} 条可用线路。",
          flush=True)
    print(f"输出：{M3U_OUT}\n      {TXT_OUT}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

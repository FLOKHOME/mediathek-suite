#!/usr/bin/env python3
"""
ard_dl.py — ARD Mediathek: Suche + Download (max. Qualität, MKV)
================================================================

Suche: serverseitig gerenderte Suchseite ardmediathek.de/suche/<q>?q=<q>
Download: yt-dlp (ARDMediathek-Extractor), HLS bis 1080p, Merge nach MKV.

Kommandos (optional, als CLI):
  search "begriff" | info <url> | dl <url> [--out DIR] [--max-height N]
                  [--subs auto|all|none] [--test]
"""
import html
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

USER_AGENT = ("Mozilla/5.0 (X11; Linux x86_64; rv:141.0) "
              "Gecko/20100101 Firefox/141.0")
HOME = Path.home()
LIB_DIR = HOME / "arte-dl" / "lib"
DEFAULT_OUT = HOME / "Videos" / "ARD"
BASE = "https://www.ardmediathek.de"
FORMAT_CHAIN = ("bv*[height<={h}]+ba[format_id*=main]/"
                "bv*[height<={h}]+ba/b[height<={h}]/b")
FROZEN = bool(getattr(sys, "frozen", False))


# --------------------------------------------------------------- yt-dlp laden
def get_ytdlp():
    try:
        import yt_dlp
        return yt_dlp
    except ImportError:
        pass
    if (LIB_DIR / "yt_dlp").is_dir():
        if str(LIB_DIR) not in sys.path:
            sys.path.insert(0, str(LIB_DIR))
        import importlib
        importlib.invalidate_caches()
        try:
            import yt_dlp
            return yt_dlp
        except ImportError:
            if str(LIB_DIR) in sys.path:
                sys.path.remove(str(LIB_DIR))
    print("[*] yt-dlp wird von PyPI geladen ...", file=sys.stderr)
    LIB_DIR.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen("https://pypi.org/pypi/yt-dlp/json",
                                timeout=30) as r:
        urls = [u["url"] for u in json.load(r)["urls"]
                if u["filename"].endswith("py3-none-any.whl")]
    wheel = LIB_DIR / "yt_dlp.whl"
    with urllib.request.urlopen(urls[0], timeout=180) as r:
        wheel.write_bytes(r.read())
    with zipfile.ZipFile(wheel) as z:
        z.extractall(LIB_DIR)
    wheel.unlink()
    if str(LIB_DIR) not in sys.path:
        sys.path.insert(0, str(LIB_DIR))
    import importlib
    importlib.invalidate_caches()
    import yt_dlp
    return yt_dlp


def http_get(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", errors="replace")


# --------------------------------------------------------------- Suche
def search(query):
    """SSR der Suchseite: Karten mit /video/-Links, schema.org Movie."""
    q = urllib.parse.quote(query)
    page = http_get(f"{BASE}/suche/{q}?q={q}")
    results, seen = [], set()
    for m in re.finditer(r'href="(/video/[^"]+)"[^>]*', page):
        path = html.unescape(m.group(1))
        url = BASE + path
        if url in seen:
            continue
        seen.add(url)
        window = page[m.end():m.end() + 3000]
        toks = [p.strip() for p in re.sub(r"<[^>]+>", "|", window).split("|")
                if p.strip()]
        dur, dur_min, t_idx = "", None, 0
        i = 0
        while i < len(toks) - 1:
            if re.fullmatch(r"\d+", toks[i]) and \
                    toks[i + 1] in ("Min.", "Std.", "Sek."):
                val, unit = int(toks[i]), toks[i + 1]
                dur += (", " if dur else "") + f"{val} {unit}"
                dur_min = (dur_min or 0) + (
                    val if unit == "Min."
                    else val * 60 if unit == "Std."
                    else max(1, val // 60))
                i += 2
                t_idx = i
                continue
            i += 1
        title = toks[t_idx] if t_idx < len(toks) else path
        meta = next((t for t in toks[t_idx:] if "∙" in t), "")
        results.append({"url": url, "title": title, "duration": dur,
                        "duration_min": dur_min, "meta": meta})
    return results


# --------------------------------------------------------------- Info
def fetch_info_dict(url):
    ytdlp = get_ytdlp()
    with ytdlp.YoutubeDL({"quiet": True, "no_warnings": True}) as ydl:
        return ydl.extract_info(url, download=False)


def info(url):
    d = fetch_info_dict(url)
    print(f"Titel:      {d.get('title')}")
    print(f"Dauer:      {round((d.get('duration') or 0)/60)} Min")
    if d.get("description"):
        print(f"Inhalt:     {d['description'][:200]}")
    print(f"Untertitel: {', '.join((d.get('subtitles') or {}).keys()) or '-'}")
    vids = [f for f in d.get("formats", []) if f.get("vcodec") != "none"]
    vids.sort(key=lambda f: f.get("tbr") or 0, reverse=True)
    for f in vids[:6]:
        print(f"  {f.get('format_id'):30} res={f.get('resolution')} "
              f"tbr={f.get('tbr')}")
    return d


# --------------------------------------------------------------- Download
def build_opts(url, out_dir, max_height=1080, subs="auto", test=False,
               container="mkv", max_size=None, duration_s=None):
    tbr_cap = ""
    if max_size and duration_s and duration_s >= 60:
        kbps = int(max_size * 8 / 1000 / duration_s) - 224
        if kbps > 300:
            tbr_cap = f"[tbr<={kbps}]"
    template = FORMAT_CHAIN
    if tbr_cap:
        template = template.replace(
            "bv*[height<={h}]", f"bv*[height<={{h}}]{tbr_cap}")
        template = template.replace(
            "/b[height<={h}]", f"/b[height<={{h}}]{tbr_cap}")
    h = max_height
    opts = {
        "format": template.format(h=h),
        "format_sort": ["res", "tbr"],
        "outtmpl": str(out_dir / "%(title)s.%(ext)s"),
        "mtime": False,
        "noprogress": False,
        **({"max_filesize": int(max_size)} if max_size else {}),
        "postprocessors": [
            {"key": "FFmpegVideoRemuxer", "preferedformat": container},
            {"key": "FFmpegMetadata"},
            {"key": "EmbedThumbnail"},
        ],
        "writethumbnail": True,
    }
    if subs == "all":
        opts.update(writesubtitles=True, subtitleslangs=["all"],
                    embedsubtitles=True)
    elif subs == "auto":
        opts.update(writesubtitles=True, subtitleslangs=["de", "deu.*"],
                    embedsubtitles=True)
    if opts.get("embedsubtitles"):
        opts["postprocessors"] = [
            opts["postprocessors"][0],
            {"key": "FFmpegSubtitlesConvertor",
             "format": "srt"},
            {"key": "FFmpegEmbedSubtitle", "already_have_subtitle": True},
            *opts["postprocessors"][1:],
        ]
    if test:
        try:
            ytdlp_mod = get_ytdlp()
            opts["download_ranges"] = ytdlp_mod.utils.download_range_func(
                [], [(0, 60)])
        except Exception:  # noqa: BLE001
            opts.pop("download_ranges", None)
        opts["force_keyframes_at_cuts"] = True
    if FROZEN:
        meipass = Path(getattr(sys, "_MEIPASS", ""))
        if meipass and ((meipass / "ffmpeg.exe").exists()
                        or (meipass / "ffmpeg").exists()):
            opts["ffmpeg_location"] = str(meipass)
    return opts


def build_args(url, out_dir, max_height=1080, subs="auto", test=False,
               container="mkv", max_size=None, duration_s=None):
    h = max_height
    tbr_cap = ""
    if max_size and duration_s and duration_s >= 60:
        kbps = int(max_size * 8 / 1000 / duration_s) - 224
        if kbps > 300:
            tbr_cap = f"[tbr<={kbps}]"
    template = FORMAT_CHAIN
    if tbr_cap:
        template = template.replace(
            "bv*[height<={h}]", f"bv*[height<={{h}}]{tbr_cap}")
        template = template.replace(
            "/b[height<={h}]", f"/b[height<={{h}}]{tbr_cap}")
    args = ["--format", template.format(h=h), "--format-sort", "res,tbr",
            "--remux-video", container, "--embed-metadata", "--embed-thumbnail",
            "--write-thumbnail", "--no-mtime",
            "--output", str(out_dir / "%(title)s.%(ext)s"), url]
    if max_size:
        args += ["--max-filesize", str(int(max_size))]
    if subs == "all":
        args += ["--write-subs", "--sub-langs", "all", "--embed-subs"]
    elif subs == "auto":
        args += ["--write-subs", "--sub-langs", "de,deu.*", "--embed-subs"]
    if test:
        args += ["--download-sections", "*0-60", "--force-keyframes-at-cuts"]
    if FROZEN:
        meipass = Path(getattr(sys, "_MEIPASS", ""))
        if meipass and ((meipass / "ffmpeg.exe").exists()
                        or (meipass / "ffmpeg").exists()):
            args += ["--ffmpeg-location", str(meipass)]
    return args


def download(url, out_dir=None, max_height=1080, subs="auto", test=False,
             container="mkv", max_size=None, duration_s=None):
    out_dir = Path(out_dir or DEFAULT_OUT).expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)
    if max_size and not duration_s:
        try:
            info = fetch_info_dict(url)
            duration_s = int(info.get("duration") or 0) or None
        except Exception:  # noqa: BLE001
            duration_s = None
    opts = build_opts(url, out_dir, max_height, subs, test, container, max_size, duration_s)
    args = build_args(url, out_dir, max_height, subs, test, container)
    print(f"[*] Lade {url} nach {out_dir}")
    try:
        ytdlp = get_ytdlp()
    except Exception as e:  # noqa: BLE001
        ytdlp = None
        if FROZEN:
            sys.exit(f"[!] yt-dlp konnte nicht geladen werden: {e}")
    if ytdlp is not None:
        with ytdlp.YoutubeDL(opts) as ydl:
            ydl.download([url])
        return
    exe = shutil.which("yt-dlp")
    argv = [exe] if exe else [sys.executable, "-m", "yt_dlp"]
    subprocess.run(argv + args, check=True,
                   env={**os.environ, "PYTHONPATH": str(LIB_DIR)})


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(0)
    cmd = sys.argv[1]
    if cmd == "search":
        for r in search(sys.argv[2]):
            print(f"  {r['title'][:50]:52} {r['duration']:9} {r['meta'][:40]}")
            print(f"    {r['url']}")
    elif cmd == "info":
        info(sys.argv[2])
    elif cmd in ("dl", "download"):
        kw = {"out_dir": None, "max_height": 1080, "subs": "auto",
              "test": False}
        argv, i = sys.argv[2:], 0
        url = argv[0]
        i = 1
        while i < len(argv):
            a = argv[i]
            if a == "--out":
                kw["out_dir"] = argv[i + 1]; i += 2
            elif a == "--max-height":
                kw["max_height"] = int(argv[i + 1]); i += 2
            elif a == "--subs":
                kw["subs"] = argv[i + 1]; i += 2
            elif a == "--test":
                kw["test"] = True; i += 1
            else:
                sys.exit(f"[!] Unbekannte Option {a!r}")
        download(url, **kw)
    else:
        print(__doc__)


if __name__ == "__main__":
    main()

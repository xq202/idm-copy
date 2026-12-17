"""Regression tests for accurate video popup targeting, SPA cleanup, and URL matching."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from idm.core.media import (
    canonicalize_video_url,
    extract_video_id_from_url,
    get_deno_path,
    resolve_media,
)
from idm.core.models import AppSettings

EXT_DIR = Path(__file__).resolve().parent.parent / "browser_extension"


def _run_deno_eval(js_code: str) -> str:
    deno_exe = get_deno_path()
    assert deno_exe, "deno executable is required for extension JS tests"
    proc = subprocess.run(
        [deno_exe, "eval", "--no-check", js_code],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
    )
    assert proc.returncode == 0, f"deno failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    return proc.stdout.strip()


def test_extension_js_syntax_valid() -> None:
    files = [
        (EXT_DIR / "page_probe.js").as_posix(),
        (EXT_DIR / "content.js").as_posix(),
        (EXT_DIR / "background.js").as_posix(),
        (EXT_DIR / "popup.js").as_posix(),
    ]
    js = f"""
const files = {json.dumps(files)};
for (const f of files) {{
  const src = await Deno.readTextFile(f);
  new Function(src);
}}
console.log("SYNTAX_OK:" + files.length);
"""
    out = _run_deno_eval(js)
    assert "SYNTAX_OK:4" in out


def test_page_probe_youtube_facebook_and_direct() -> None:
    probe_path = (EXT_DIR / "page_probe.js").as_posix()
    js = f"""
globalThis.__IDM_TEST__ = true;
function assertEq(a, b, msg) {{
  if (a !== b) throw new Error(msg + ": expected " + JSON.stringify(b) + ", got " + JSON.stringify(a));
}}
const mockListeners = {{}};
globalThis.window = {{
  addEventListener: (t, fn) => {{ mockListeners[t] = fn; }},
  dispatchEvent: (e) => {{ if (mockListeners[e.type]) mockListeners[e.type](e); }},
  location: undefined
}};
globalThis.location = {{ hostname: "www.youtube.com", href: "https://www.youtube.com/" }};
new Function(await Deno.readTextFile({json.dumps(probe_path)}))();

// 1. YouTube player getVideoData() isolation
const ytPlayer = {{
  getVideoData: () => ({{ video_id: "dQw4w9WgXcQ", title: "Exact YT Video" }}),
  querySelectorAll: () => [{{}}]
}};
const ytVideo = {{
  currentSrc: "blob:https://www.youtube.com/111",
  parentElement: ytPlayer,
  closest: (sel) => (sel.includes(".html5-video-player") ? ytPlayer : null),
  querySelectorAll: () => []
}};
const resYt = globalThis.__idmPageProbeTest.probeVideoElement(ytVideo);
assertEq(resYt.videoId, "dQw4w9WgXcQ", "YT videoId");
assertEq(resYt.url, "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "YT url");
assertEq(resYt.title, "Exact YT Video", "YT title");

// 2. Facebook React fiber stops at multi-video container & ignores outer feed post ID
globalThis.location = {{ hostname: "www.facebook.com", href: "https://www.facebook.com/" }};
const outerFeedNode = {{
  __reactProps$outer: {{ videoID: "999999999999" }},
  querySelectorAll: (sel) => (sel === "video" ? [{{}}, {{}}] : [])
}};
const cyclicProps = {{
  videoID: "2072172090069739",
  playable_url_quality_hd: "https://video.fbcdn.net/v/hd_clip.mp4"
}};
cyclicProps.self = cyclicProps;
const fbCard = {{
  parentElement: outerFeedNode,
  querySelectorAll: (sel) => (sel === "video" ? [fbVideo] : []),
  __reactFiber$card: {{
    return: {{
      return: {{
        memoizedProps: cyclicProps
      }}
    }}
  }}
}};
var fbVideo = {{
  currentSrc: "blob:https://www.facebook.com/222",
  parentElement: fbCard,
  querySelectorAll: () => []
}};
const resFb = globalThis.__idmPageProbeTest.probeVideoElement(fbVideo);
assertEq(resFb.videoId, "2072172090069739", "FB videoId");
assertEq(resFb.url, "https://www.facebook.com/watch/?v=2072172090069739", "FB canonical url");
assertEq(resFb.directUrl, "https://video.fbcdn.net/v/hd_clip.mp4", "FB directUrl");

// 3. HLS.js direct stream fallback when <video> uses blob:
globalThis.location = {{ hostname: "stream.example.com", href: "https://stream.example.com/watch" }};
const hlsVideo = {{
  currentSrc: "blob:https://stream.example.com/333",
  _hls: {{ url: "https://cdn.example.com/video_720p.m3u8" }},
  querySelectorAll: () => []
}};
const resHls = globalThis.__idmPageProbeTest.probeVideoElement(hlsVideo);
assertEq(resHls.directUrl, "https://cdn.example.com/video_720p.m3u8", "HLS.js directUrl");
console.log("PROBE_OK");
"""
    out = _run_deno_eval(js)
    assert "PROBE_OK" in out


def test_content_dom_isolation_scoring_and_partitioning() -> None:
    content_path = (EXT_DIR / "content.js").as_posix()
    js = f"""
globalThis.__IDM_TEST__ = true;
function assert(cond, msg) {{
  if (!cond) throw new Error(msg || "assertion failed");
}}
function makeLink(href, parent) {{
  return {{
    tagName: "A",
    href,
    parentElement: parent,
    getAttribute: (k) => (k === "href" ? href : "")
  }};
}}
function makeVideo(opts) {{
  const attrs = {{}};
  const v = {{
    tagName: "VIDEO",
    currentSrc: opts.currentSrc || "",
    src: opts.src || "",
    paused: opts.paused ?? true,
    muted: opts.muted ?? false,
    ended: false,
    readyState: 4,
    isConnected: true,
    parentElement: opts.parentElement || null,
    _rect: opts.rect || {{ left: 0, top: 0, right: 640, bottom: 360, width: 640, height: 360 }},
    getBoundingClientRect() {{ return this._rect; }},
    querySelectorAll: () => [],
    setAttribute: (k, val) => {{ attrs[k] = String(val); }},
    getAttribute: (k) => attrs[k] ?? null,
    removeAttribute: (k) => {{ delete attrs[k]; }}
  }};
  return v;
}}

let allVideos = [];
globalThis.window = {{ innerWidth: 1280, innerHeight: 720 }};
globalThis.document = {{
  querySelectorAll: (sel) => (sel === "video" ? allVideos : [])
}};
globalThis.location = {{
  hostname: "www.facebook.com",
  href: "https://www.facebook.com/"
}};
globalThis.chrome = {{}};

new Function(await Deno.readTextFile({json.dumps(content_path)}))();
const T = globalThis.__idmContentTest;

// 1. Facebook multi-post feed isolation & preloaded sniffed media isolation
const feed = {{
  tagName: "DIV",
  parentElement: null,
  querySelectorAll: (sel) => (sel === "video" ? [v1, v2] : [link1, link2])
}};
const post1 = {{
  tagName: "DIV",
  parentElement: feed,
  querySelectorAll: (sel) => (sel === "video" ? [v1] : [link1])
}};
const post2 = {{
  tagName: "DIV",
  parentElement: feed,
  querySelectorAll: (sel) => (sel === "video" ? [v2] : [link2])
}};
var link1 = makeLink("https://www.facebook.com/user/videos/111111111/", post1);
var link2 = makeLink("https://www.facebook.com/user/videos/222222222/", post2);
var v1 = makeVideo({{ parentElement: post1, currentSrc: "https://cdn.example.com/v1.mp4", paused: false, muted: true, rect: {{ left: 20, top: 20, right: 200, bottom: 120, width: 180, height: 100 }} }});
var v2 = makeVideo({{ parentElement: post2, currentSrc: "blob:https://www.facebook.com/v2", paused: true, rect: {{ left: 160, top: 100, right: 1120, bottom: 640, width: 960, height: 540 }} }});
allVideos = [v1, v2];
T.setState({{ isVideoSite: true, myFrameId: 0 }});

const ctx2 = T.resolveVideoContext(v2);
assert(ctx2.videoId === "222222222", "Expected post2 videoId 222222222, got " + ctx2.videoId);
assert(ctx2.url.includes("222222222"), "Expected post2 URL, got " + ctx2.url);

// Preloaded next video (999999999) + matching 222222222 + unrelated iframe + other <video> src
const sniffed = [
  {{ url: "https://www.facebook.com/watch/?v=999999999", videoId: "999999999", frameId: 0 }},
  {{ url: "https://www.facebook.com/watch/?v=222222222", videoId: "222222222", frameId: 0 }},
  {{ url: "https://cdn.example.com/v1.mp4", videoId: "", frameId: 0 }},
  {{ url: "https://cdn.example.com/iframe_ad.mp4", videoId: "", frameId: 4 }}
];
const part = T.partitionSniffedMedia(ctx2, sniffed, new Set(["https://cdn.example.com/v1.mp4"]), 0);
assert(part.primary.length === 1 && part.primary[0].videoId === "222222222", "Only 222222222 must be primary");
assert(part.other.length === 3, "Preloaded/other video/other frame must go to other, got " + part.other.length);

// 2. Scoring: muted 180x100 playing ad must NOT beat centered 960x540 main video; offscreen must lose
const offscreen = makeVideo({{ paused: false, rect: {{ left: 0, top: -900, right: 1000, bottom: 30, width: 1000, height: 930 }} }});
allVideos = [v1, offscreen, v2];
const winner = T.findBestVideoElement();
assert(winner === v2, "Expected centered main video v2 to beat tiny muted ad v1 and offscreen video");

// Hover overrides scoring
T.setState({{ hoveredMediaEl: v1, hoveredAt: Date.now() }});
assert(T.findBestVideoElement() === v1, "Hovered video should win");
T.setState({{ hoveredMediaEl: null, hoveredAt: 0 }});

// 3. Feed homepage classifier
for (const feedUrl of [
  "https://www.facebook.com/",
  "https://www.facebook.com/watch/",
  "https://www.youtube.com/",
  "https://www.tiktok.com/foryou",
  "https://www.instagram.com/reels/",
  "https://x.com/home",
  "https://www.reddit.com/"
]) {{
  assert(T.isFeedHomepageUrl(feedUrl) === true, "Expected feed homepage true for " + feedUrl);
}}
for (const vidUrl of [
  "https://www.facebook.com/watch/?v=222222222",
  "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
  "https://www.tiktok.com/@user/video/71234567890",
  "https://x.com/user/status/1234567890"
]) {{
  assert(T.isFeedHomepageUrl(vidUrl) === false, "Expected dedicated video false for " + vidUrl);
}}
console.log("CONTENT_OK");
"""
    out = _run_deno_eval(js)
    assert "CONTENT_OK" in out


def test_background_spa_clear_canonicalize_and_ad_filter() -> None:
    bg_path = (EXT_DIR / "background.js").as_posix()
    js = f"""
globalThis.__IDM_TEST__ = true;
function assert(cond, msg) {{
  if (!cond) throw new Error(msg || "assertion failed");
}}
const sentMessages = [];
globalThis.navigator = {{ userAgent: "TestUA" }};
globalThis.chrome = {{
  storage: {{ local: {{ get: async (d) => d }} }},
  action: {{ setBadgeText: async () => {{}}, setBadgeBackgroundColor: async () => {{}} }},
  tabs: {{
    sendMessage: async (tabId, msg) => {{ sentMessages.push({{ tabId, msg }}); }}
  }},
  runtime: {{ onMessage: {{ addListener: () => {{}} }} }}
}};

new Function(await Deno.readTextFile({json.dumps(bg_path)}))();
const B = globalThis.__idmBgTest;

// 1. SPA URL change clears tabMedia WITHOUT requiring changeInfo.status === "loading"
B.tabUrls.set(7, "https://www.youtube.com/watch?v=aaaaaaaaaaa");
B.addMediaToTab(7, {{ url: "https://cdn.example.com/old_video.mp4", filename: "old.mp4" }});
assert(B.tabMedia.get(7).length === 1, "Expected seeded media");

// Same-URL hash change must NOT wipe media
B.handleTabUpdated(7, {{ url: "https://www.youtube.com/watch?v=aaaaaaaaaaa#t=42" }}, {{}});
assert(B.tabMedia.get(7).length === 1, "Hash change must preserve tabMedia");

// SPA navigation to new video URL (no status: loading) MUST wipe tabMedia
B.handleTabUpdated(7, {{ url: "https://www.youtube.com/watch?v=bbbbbbbbbbb" }}, {{}});
assert(!B.tabMedia.has(7), "SPA URL change must clear stale tabMedia");
assert(B.tabUrls.get(7) === "https://www.youtube.com/watch?v=bbbbbbbbbbb", "tabUrls updated");

// 2. YouTube canonicalization strips playlist params
assert(
  B.canonicalizeMediaUrl("https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=RDdQw4w9WgXcQ&index=2") ===
    "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
  "Should strip list & index"
);
assert(
  B.canonicalizeMediaUrl("https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ?autoplay=1") ===
    "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
  "Should canonicalize embed URL"
);

// 3. Ad domain filtering
assert(B.isAdMediaUrl("https://pubads.g.doubleclick.net/gampad/ad.mp4") === true, "doubleclick ad");
assert(B.isAdMediaUrl("https://pagead2.googlesyndication.com/video.mp4") === true, "googlesyndication ad");
assert(B.isAdMediaUrl("https://video.fhan18-1.fna.fbcdn.net/v/t42/clip.mp4") === false, "fbcdn real video");

console.log("BG_OK");
"""
    out = _run_deno_eval(js)
    assert "BG_OK" in out


def test_media_canonicalize_and_multi_entry_id_matching(monkeypatch) -> None:
    assert (
        canonicalize_video_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=PL123&index=4")
        == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    )
    assert (
        canonicalize_video_url("https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ?rel=0")
        == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    )
    assert extract_video_id_from_url("https://www.facebook.com/user/videos/pcb.999/222222222/") == "222222222"
    assert extract_video_id_from_url("https://youtu.be/dQw4w9WgXcQ?si=abc") == "dQw4w9WgXcQ"

    class FakeYDL:
        def __init__(self, _opts):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def extract_info(self, url, download=False):
            return {
                "title": "Album Post",
                "entries": [
                    {
                        "id": "111111111",
                        "title": "First Photo Video",
                        "webpage_url": "https://www.facebook.com/watch/?v=111111111",
                        "duration": 10,
                        "formats": [{"vcodec": "h264", "acodec": "aac", "height": 720, "ext": "mp4"}],
                    },
                    {
                        "id": "222222222",
                        "title": "Exact Clicked Video",
                        "webpage_url": "https://www.facebook.com/watch/?v=222222222",
                        "duration": 45,
                        "formats": [{"vcodec": "h264", "acodec": "aac", "height": 1080, "ext": "mp4"}],
                    },
                ],
            }

    fake_mod = SimpleNamespace(YoutubeDL=FakeYDL)
    monkeypatch.setitem(sys.modules, "yt_dlp", fake_mod)

    res = resolve_media(
        "https://www.facebook.com/user/videos/pcb.999/222222222/",
        AppSettings(),
        use_cache=False,
    )
    assert res.error == ""
    assert res.title == "Exact Clicked Video"
    assert res.page_url == "https://www.facebook.com/watch/?v=222222222"
    assert res.formats and all(f.target_url == "https://www.facebook.com/watch/?v=222222222" for f in res.formats)

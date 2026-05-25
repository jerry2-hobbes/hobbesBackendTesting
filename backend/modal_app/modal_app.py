"""
Modal app for rrweb-to-video conversion.

Converts rrweb DOM recording events to MP4 video using Playwright and ffmpeg.
This runs as a serverless function on Modal.com infrastructure.

Deploy with: modal deploy modal_app/modal_app.py
Test with: modal run modal_app/modal_app.py
"""

import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Optional

import modal

# Modal app definition
app = modal.App("hobbes-video-converter")

# Container image with Playwright, ffmpeg, and rrweb-player bundled
image = (
    modal.Image.debian_slim(python_version="3.11")
    .apt_install("ffmpeg", "nodejs", "npm")
    .pip_install("playwright")
    .run_commands(
        "playwright install chromium --with-deps",
        # Install rrweb-player locally to avoid CDN/cross-site issues
        # Must match HobbesRecorder version (2.0.0-alpha.18)
        "npm install --prefix /opt/rrweb rrweb-player@2.0.0-alpha.18",
    )
)

def get_rrweb_player_html() -> str:
    """Build HTML with rrweb-player inlined from local npm install (avoids CDN issues)."""
    # Try multiple possible paths for different rrweb-player versions
    possible_js_paths = [
        Path("/opt/rrweb/node_modules/rrweb-player/dist/index.js"),  # 1.x
        Path("/opt/rrweb/node_modules/rrweb-player/dist/rrweb-player.umd.cjs"),  # 2.x
    ]
    css_path = Path("/opt/rrweb/node_modules/rrweb-player/dist/style.css")

    js_content = None
    for js_path in possible_js_paths:
        if js_path.exists():
            js_content = js_path.read_text()
            print(f"Using rrweb-player JS from: {js_path}")
            break

    if js_content is None:
        # List actual files for debugging
        dist_dir = Path("/opt/rrweb/node_modules/rrweb-player/dist")
        actual_files = list(dist_dir.glob("*")) if dist_dir.exists() else []
        raise RuntimeError(
            f"rrweb-player JS not found in: {possible_js_paths}. "
            f"Actual files in dist/: {[f.name for f in actual_files]}"
        )

    css_content = css_path.read_text() if css_path.exists() else ""

    return f"""
<!DOCTYPE html>
<html>
<head>
    <meta charset="UTF-8">
    <title>rrweb replay</title>
    <style>{css_content}</style>
    <style>
        body {{ margin: 0; padding: 0; overflow: hidden; background: #1a1a2e; }}
        .rr-player {{ width: 100vw !important; height: 100vh !important; }}
        .rr-player__frame {{ width: 100% !important; height: 100% !important; }}
    </style>
</head>
<body>
    <script>{js_content}</script>
    <script>
        window.initPlayer = function(events, width, height) {{
            // Handle different rrweb-player export formats (1.x vs 2.x, UMD vs ESM)
            const RRWebPlayer = rrwebPlayer.default || rrwebPlayer.rrwebPlayer || rrwebPlayer;
            console.log('RRWebPlayer constructor:', typeof RRWebPlayer);

            const player = new RRWebPlayer({{
                target: document.body,
                props: {{
                    events: events,
                    width: width,
                    height: height,
                    autoPlay: false,
                    showController: false,
                    skipInactive: false,
                    showWarning: false,
                    showDebug: false,
                    mouseTail: false,
                }}
            }});
            window.player = player;
            return player;
        }};

        window.seekTo = function(timeOffset) {{
            if (window.player && window.player.goto) {{
                window.player.goto(timeOffset);
            }}
        }};

        window.getPlayerState = function() {{
            return window.player ? 'ready' : 'not-ready';
        }};

        window.getDuration = function() {{
            if (window.player && window.player.getMetaData) {{
                const meta = window.player.getMetaData();
                return meta.totalTime || 0;
            }}
            return 0;
        }};
    </script>
</body>
</html>
"""


@app.function(
    image=image,
    memory=16384,  # 16GB RAM for large recordings
    timeout=21600,  # 6 hours max
    retries=1,
)
def rrweb_to_video(
    events_json: str,
    width: int = 1280,
    height: int = 720,
    fps: int = 15,
) -> bytes:
    """
    Convert rrweb events JSON to MP4 video.

    Args:
        events_json: JSON string of rrweb events
        width: Output video width
        height: Output video height
        fps: Frames per second

    Returns:
        MP4 video as bytes
    """
    from playwright.sync_api import sync_playwright

    # Validate input parameters
    if not (320 <= width <= 3840):
        raise ValueError(f"Invalid width {width}: must be between 320 and 3840")
    if not (240 <= height <= 2160):
        raise ValueError(f"Invalid height {height}: must be between 240 and 2160")
    if not (1 <= fps <= 60):
        raise ValueError(f"Invalid fps {fps}: must be between 1 and 60")

    # Check events_json size (2GB limit)
    if len(events_json) > 2 * 1024 * 1024 * 1024:
        raise ValueError("Events JSON too large: max 2GB")

    # Parse and validate events
    events = json.loads(events_json)
    if not isinstance(events, list) or len(events) == 0:
        raise ValueError("Invalid events JSON: must be a non-empty array")

    print(f"Processing {len(events)} rrweb events at {width}x{height} @ {fps}fps")

    # Normalize timestamps to start from 0 (matches HobbesRecorder player behavior)
    # This is critical for rrweb-player to work correctly with our recordings
    first_timestamp = events[0].get("timestamp", 0)
    if first_timestamp > 0:
        print(f"Normalizing timestamps, shifting by {first_timestamp}ms")
        for event in events:
            if "timestamp" in event:
                event["timestamp"] = event["timestamp"] - first_timestamp

    # Adjust CSS events around ALL FullSnapshots (match HobbesRecorder player behavior)
    # This moves CSS events within 2s of any snapshot to the snapshot timestamp,
    # preventing CSS flash for modals, route changes, etc.
    FULL_SNAPSHOT_TYPE = 2
    INCREMENTAL_SNAPSHOT_TYPE = 3
    CSS_SOURCES = {8, 13, 15}  # StyleSheetRule, StyleDeclaration, AdoptedStyleSheet
    WINDOW_MS = 2000

    # Find all FullSnapshot indices
    snapshot_indices = [
        idx for idx, event in enumerate(events)
        if event.get("type") == FULL_SNAPSHOT_TYPE
    ]

    css_adjusted_count = 0
    for si, snapshot_idx in enumerate(snapshot_indices):
        snapshot_ts = events[snapshot_idx].get("timestamp", 0)
        cutoff = snapshot_ts + WINDOW_MS
        # Limit scope to before the next snapshot
        next_snapshot_idx = snapshot_indices[si + 1] if si + 1 < len(snapshot_indices) else len(events)

        for i in range(snapshot_idx + 1, next_snapshot_idx):
            event = events[i]
            if event.get("timestamp", 0) > cutoff:
                break
            if event.get("type") == INCREMENTAL_SNAPSHOT_TYPE:
                source = event.get("data", {}).get("source")
                if source in CSS_SOURCES:
                    event["timestamp"] = snapshot_ts
                    css_adjusted_count += 1

    if css_adjusted_count > 0:
        events.sort(key=lambda e: e.get("timestamp", 0))
    print(f"Adjusted {css_adjusted_count} CSS events across {len(snapshot_indices)} snapshots")

    # Calculate duration from normalized events
    last_timestamp = events[-1].get("timestamp", 0)
    duration_ms = last_timestamp  # First timestamp is now 0
    duration_sec = duration_ms / 1000
    total_frames = max(1, int(duration_sec * fps))

    print(f"Duration: {duration_sec:.1f}s, Total frames: {total_frames}")

    # Create temp directory for frames
    with tempfile.TemporaryDirectory(prefix="rrweb-frames-") as temp_dir:
        temp_path = Path(temp_dir)
        frames_dir = temp_path / "frames"
        frames_dir.mkdir()
        output_file = temp_path / "output.mp4"

        # Write events to a JSON file on disk. The browser loads this via
        # file:// protocol instead of receiving events through page.evaluate(),
        # which crashes Chromium on large recordings because CDP serializes the
        # entire payload through a single WebSocket message.
        events_file = temp_path / "events.json"
        events_file.write_text(json.dumps(events))
        del events  # Free ~hundreds of MB — browser loads from file

        # Build player HTML that auto-loads events from the local file
        base_html = get_rrweb_player_html()
        autoload_script = f"""<script>
(async function() {{
    try {{
        const resp = await fetch('./events.json');
        window.__events = await resp.json();
        window.initPlayer(window.__events, {width}, {height});
    }} catch(e) {{
        // XHR fallback for file:// protocol
        try {{
            const events = await new Promise((resolve, reject) => {{
                const xhr = new XMLHttpRequest();
                xhr.open('GET', './events.json', true);
                xhr.responseType = 'json';
                xhr.onload = () => resolve(xhr.response);
                xhr.onerror = () => reject(new Error('XHR failed'));
                xhr.send();
            }});
            window.initPlayer(events, {width}, {height});
        }} catch(e2) {{
            window.__loadError = e.message + ' | ' + e2.message;
        }}
    }}
}})();
</script>"""
        player_html = base_html.replace('</body>', autoload_script + '\n</body>')
        html_file = temp_path / "player.html"
        html_file.write_text(player_html)

        # Capture frames in chunks, restarting the browser between chunks
        # to prevent memory accumulation over thousands of screenshots.
        CHUNK_SIZE = 2000
        frame_interval_ms = 1000 / fps
        last_progress = 0
        max_retries = 3

        total_chunks = (total_frames + CHUNK_SIZE - 1) // CHUNK_SIZE
        print(f"Will capture {total_frames} frames in {total_chunks} chunk(s) of up to {CHUNK_SIZE}")

        for chunk_idx, chunk_start in enumerate(range(0, total_frames, CHUNK_SIZE)):
            chunk_end = min(chunk_start + CHUNK_SIZE, total_frames)
            print(f"Chunk {chunk_idx + 1}/{total_chunks}: frames {chunk_start}-{chunk_end - 1}")

            with sync_playwright() as p:
                # Security note: These flags are required for running Chromium in
                # containerized environments (Modal). The container is isolated and
                # only processes trusted rrweb events from our own recordings.
                browser = p.chromium.launch(
                    headless=True,
                    args=[
                        "--no-sandbox",
                        "--disable-setuid-sandbox",
                        "--disable-dev-shm-usage",
                        "--disable-gpu",
                        "--disable-web-security",
                        "--allow-file-access-from-files",
                        "--allow-file-access",
                        "--js-flags=--max-old-space-size=12288",
                    ],
                )

                page = browser.new_page(viewport={"width": width, "height": height})

                # Capture console errors for debugging (first chunk only to reduce noise)
                if chunk_idx == 0:
                    page.on("console", lambda msg: print(f"Browser: {msg.type}: {msg.text}"))
                    page.on("pageerror", lambda err: print(f"Page error: {err}"))
                    page.on("requestfailed", lambda req: print(f"Request failed: {req.url} - {req.failure}"))

                # Navigate to local HTML file — browser loads events.json natively
                # via fetch/XHR, avoiding CDP serialization entirely.
                for attempt in range(max_retries):
                    try:
                        page.goto(f"file://{html_file}", wait_until="load")
                        page.wait_for_function(
                            "window.getPlayerState() === 'ready'",
                            timeout=120000,
                        )
                        break
                    except Exception as e:
                        if attempt == max_retries - 1:
                            load_error = "unknown"
                            try:
                                load_error = page.evaluate(
                                    "window.__loadError || 'no error captured'"
                                )
                            except Exception:
                                pass
                            raise RuntimeError(
                                f"Player init failed after {max_retries} attempts: {e}. "
                                f"Load error: {load_error}"
                            )
                        print(f"Player init failed (attempt {attempt + 1}): {e}")
                        page.reload(wait_until="load")

                # Wait for initial render
                page.wait_for_timeout(1000)

                if chunk_idx == 0:
                    print("Player initialized, starting frame capture...")

                # Capture frames for this chunk
                for frame_num in range(chunk_start, chunk_end):
                    time_offset = frame_num * frame_interval_ms

                    # Seek to position
                    page.evaluate(f"window.seekTo({time_offset})")

                    # Small delay for rendering
                    page.wait_for_timeout(50)

                    # Capture screenshot
                    frame_path = frames_dir / f"frame_{frame_num:06d}.png"
                    page.screenshot(path=str(frame_path), type="png")

                    # Progress update every 10%
                    progress = int((frame_num / total_frames) * 100)
                    if progress >= last_progress + 10:
                        print(f"Progress: {progress}% ({frame_num}/{total_frames} frames)")
                        last_progress = progress

                browser.close()
            print(f"Chunk {chunk_idx + 1}/{total_chunks} complete")

        print("Frame capture complete, encoding video...")

        # Encode frames to video with ffmpeg
        ffmpeg_cmd = [
            "ffmpeg",
            "-y",
            "-framerate", str(fps),
            "-i", str(frames_dir / "frame_%06d.png"),
            "-c:v", "libx264",
            "-preset", "fast",
            "-crf", "23",
            "-pix_fmt", "yuv420p",
            "-movflags", "+faststart",
            str(output_file),
        ]

        result = subprocess.run(
            ffmpeg_cmd,
            capture_output=True,
            text=True,
        )

        if result.returncode != 0:
            raise RuntimeError(f"ffmpeg failed: {result.stderr}")

        if not output_file.exists():
            raise RuntimeError("ffmpeg did not produce output file")

        video_bytes = output_file.read_bytes()
        print(f"Video encoded: {len(video_bytes)} bytes")

        return video_bytes


@app.function(
    image=image,
    memory=16384,  # 16GB RAM for large recordings
    timeout=21600,  # 6 hours max
    retries=1,
)
def process_from_urls(
    events_url: str,
    audio_url: Optional[str] = None,
    width: int = 1280,
    height: int = 720,
    fps: int = 15,
) -> bytes:
    """
    Download source files from Supabase URLs and convert to video.

    This avoids passing large payloads (~200MB+) through Modal's RPC protocol.
    The Modal container (16GB) downloads files directly from Supabase.

    Args:
        events_url: Public Supabase URL for events JSON file
        audio_url: Optional public Supabase URL for audio file
        width: Output video width
        height: Output video height
        fps: Frames per second

    Returns:
        MP4 video (with audio if provided) as bytes
    """
    import urllib.request

    print(f"Downloading events JSON from URL...")
    resp = urllib.request.urlopen(events_url)
    events_json = resp.read().decode('utf-8')
    print(f"Downloaded events: {len(events_json)} bytes")

    audio_data = None
    if audio_url:
        print(f"Downloading audio from URL...")
        resp = urllib.request.urlopen(audio_url)
        audio_data = resp.read()
        print(f"Downloaded audio: {len(audio_data)} bytes")

    return rrweb_to_video_with_audio.local(
        events_json=events_json,
        audio_data=audio_data,
        width=width,
        height=height,
        fps=fps,
    )


@app.function(
    image=image,
    memory=16384,  # 16GB RAM for large recordings
    timeout=21600,  # 6 hours max
    retries=1,
)
def rrweb_to_video_with_audio(
    events_json: str,
    audio_data: Optional[bytes] = None,
    width: int = 1280,
    height: int = 720,
    fps: int = 15,
) -> bytes:
    """
    Convert rrweb events to video and merge with audio if provided.

    Args:
        events_json: JSON string of rrweb events
        audio_data: Optional audio file bytes (webm/mp3)
        width: Output video width
        height: Output video height
        fps: Frames per second

    Returns:
        MP4 video (with audio if provided) as bytes
    """
    # First convert rrweb to video
    video_bytes = rrweb_to_video.local(
        events_json=events_json,
        width=width,
        height=height,
        fps=fps,
    )

    if not audio_data:
        return video_bytes

    # Merge audio with video
    print("Merging audio with video...")

    with tempfile.TemporaryDirectory(prefix="rrweb-merge-") as temp_dir:
        temp_path = Path(temp_dir)
        video_file = temp_path / "video.mp4"
        audio_file = temp_path / "audio.webm"
        output_file = temp_path / "output.mp4"

        video_file.write_bytes(video_bytes)
        audio_file.write_bytes(audio_data)

        ffmpeg_cmd = [
            "ffmpeg",
            "-y",
            "-i", str(video_file),
            "-i", str(audio_file),
            "-c:v", "libx264",
            "-preset", "fast",
            "-crf", "23",
            "-c:a", "aac",
            "-b:a", "128k",
            "-shortest",
            "-movflags", "+faststart",
            str(output_file),
        ]

        result = subprocess.run(
            ffmpeg_cmd,
            capture_output=True,
            text=True,
        )

        if result.returncode != 0:
            raise RuntimeError(f"ffmpeg merge failed: {result.stderr}")

        merged_bytes = output_file.read_bytes()
        print(f"Merged video: {len(merged_bytes)} bytes")

        return merged_bytes


# Local entrypoint for testing
@app.local_entrypoint()
def test_conversion():
    """Test the conversion with sample rrweb events."""
    # Minimal rrweb events for testing
    sample_events = [
        {
            "type": 4,
            "data": {"href": "https://example.com", "width": 1920, "height": 1080},
            "timestamp": 1000,
        },
        {
            "type": 2,
            "data": {
                "node": {
                    "type": 0,
                    "childNodes": [
                        {
                            "type": 1,
                            "name": "html",
                            "publicId": "",
                            "systemId": "",
                            "id": 1,
                        },
                        {
                            "type": 2,
                            "tagName": "html",
                            "attributes": {},
                            "childNodes": [
                                {
                                    "type": 2,
                                    "tagName": "head",
                                    "attributes": {},
                                    "childNodes": [],
                                    "id": 3,
                                },
                                {
                                    "type": 2,
                                    "tagName": "body",
                                    "attributes": {},
                                    "childNodes": [
                                        {
                                            "type": 2,
                                            "tagName": "h1",
                                            "attributes": {},
                                            "childNodes": [
                                                {
                                                    "type": 3,
                                                    "textContent": "Hello World",
                                                    "id": 6,
                                                }
                                            ],
                                            "id": 5,
                                        }
                                    ],
                                    "id": 4,
                                },
                            ],
                            "id": 2,
                        },
                    ],
                    "id": 0,
                },
                "initialOffset": {"left": 0, "top": 0},
            },
            "timestamp": 1000,
        },
        {
            "type": 3,
            "data": {"source": 0, "texts": [], "attributes": [], "removes": [], "adds": []},
            "timestamp": 5000,
        },
    ]

    events_json = json.dumps(sample_events)

    print("Testing rrweb to video conversion...")
    video_bytes = rrweb_to_video.remote(
        events_json=events_json,
        width=1280,
        height=720,
        fps=10,
    )

    print(f"Test successful! Generated {len(video_bytes)} bytes")

    # Save to file for inspection
    output_path = Path("test_output.mp4")
    output_path.write_bytes(video_bytes)
    print(f"Saved to {output_path}")

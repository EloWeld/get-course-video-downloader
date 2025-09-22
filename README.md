## GetCourse segmented video downloader CLI (M3U8 to MP4)

This CLI downloads the media playlist (M3U8) used by the GetCourse player, extracts `.bin` segment URLs, downloads them (sequentially or in parallel), and muxes them into a final `.mp4` via `ffmpeg` without re-encoding.

Based on `get_course_dwnloader_cli.py`.

### How to obtain the playlist URL in your browser (DevTools)

Follow these steps to capture the correct playlist URL that this tool expects:

1. Open the page with the video in your browser and make sure you are logged in.
2. Open Developer Tools (macOS: Cmd+Opt+I; Windows/Linux: Ctrl+Shift+I).
3. Switch to the Network tab.
4. Clear the network log (click the Clear icon).
5. Start playing the video.
6. You should see many requests for `.bin` files (these are segment files).
7. There will also be a request above them that is the playlist request. It typically looks like:
   `https://player-ua.gceuproxy.com/api/playlist/media/xxxxxxxxxxccexxxxxxxxxxxxxxxxxxx/xxxxxxxxxxccexxxxxxxxxxxxxxxxxxx/360?consumer=vod&sid=&user-cdn=cloudflare&version=40%3A2%3A1%3A1%3Acloudflare&user-id=<user_id_here>&jwt=<jwt_token_here>`
8. Right-click this request → Copy → Copy link address. This is the URL you pass to this CLI (do not use the individual `.bin` links).

Notes:

- The URL must start with `.../api/playlist/media/...` and must NOT end with `.bin`.
- Keep all query parameters intact (`user-id`, `jwt`, `sid`, etc.) — they are required for access.
- You may see several quality variants (e.g., `/360`, `/720`). Choose the one you want to download.

## Requirements

- Python 3.10+
- `ffmpeg` available in PATH
- `pip` to install dependencies

Python dependencies (see `requirements.txt`):

- `requests`
- `tqdm` (optional; without it you simply won’t see a progress bar)

### Install `ffmpeg`

- macOS:

```bash
brew install ffmpeg
```

- Ubuntu/Debian:

```bash
sudo apt update && sudo apt install -y ffmpeg
```

- Windows (one of the options):

```bash
choco install ffmpeg
# or
scoop install ffmpeg
```

## Install Python dependencies

Recommended (but optional) virtual environment:

```bash
python3 -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

## Quick start

### 1) Single download from a playlist URL

```bash
python3 get_course_dwnloader_cli.py "https://player-ua.gceuproxy.com/api/playlist/media/.../360?..." \
  -o ./segments_360 \
  -f out_360.mp4 \
  -w 8 \
  -d 0.2
```

Where:

- `-o/--output-dir` — directory to store segments
- `-f/--output-file` — resulting MP4 file name
- `-w/--workers` — number of parallel downloads (improves speed)
- `-d/--delay` — delay between requests (seconds)

Optional:

- `-s/--start-segment` — skip the first N segments of the playlist
- `-m/--max-segments` — download at most N segments (useful for testing)

### 2) Batch download from a file

Prepare a text file with one record per line in the format `title;URL`. Lines starting with `#` or `//` are treated as comments. Empty lines are allowed.

Example (`download_file_example.txt`):

```text
# Comments and empty lines are allowed

Module 1;https://example.com/path/to/playlist1.m3u8
Module 2;https://example.com/path/to/playlist2.m3u8
```

Run batch mode:

```bash
python3 get_course_dwnloader_cli.py -L download_file_example.txt -o segments -w 8
```

In batch mode:

- The segments folder for each entry will be `segments_<title>` (e.g., `segments_Module 1`).
- The resulting file name is `<title>.mp4` (e.g., `Module 1.mp4`).

Note: the `-p/--output-pattern` option currently isn’t used to build the final file name; the output file name is derived from `title`.

## CLI options

- `url` — positional argument: the M3U8 playlist URL for single download. Omit when using `-L`.
- `-o, --output-dir` — directory for segments (default: `segments`).
- `-f, --output-file` — resulting MP4 file name (default: `output.mp4`).
- `-L, --list-file` — path to a text file with `title;URL` lines for batch mode.
- `-p, --output-pattern` — file name template for batch mode (currently not used).
- `-d, --delay` — delay between segment requests in seconds (default: `0.0`).
- `-m, --max-segments` — limit the number of downloaded segments.
- `-w, --workers` — number of parallel downloads (default: `1`).
- `-s, --start-segment` — starting segment index (offset within the playlist).
- `--auto-combine` — reserved flag; combining into MP4 is performed automatically anyway.
- `-v, --verbose` — verbose logging.

Show built-in help:

```bash
python3 get_course_dwnloader_cli.py -h
```

## How it works (short)

1. The script downloads the M3U8 and saves it into the segments directory as `playlist_media.m3u8`.
2. It extracts all `.bin` segment URLs and downloads them (in parallel when `--workers > 1`).
3. It concatenates all segments into an intermediate `combined_temp.ts` and uses `ffmpeg` to produce the final `.mp4` without re-encoding.

## Troubleshooting

- "`ffmpeg: command not found`" — install `ffmpeg` and restart your terminal.
- `403/404` errors — the resource may be protected, expired, or require specific headers/cookies. Try lowering `--workers`, increasing `--delay`, and make sure your playlist URL is still valid.
- Empty `.bin` files — temporary network issues. Retry; you can increase `--delay` and/or decrease `--workers`.
- Too slow — increase `--workers` (e.g., 8–16), but be mindful of the server limits and policies.

## Legal notice

Use this tool only for content you are legally allowed to download. The author is not responsible for misuse.

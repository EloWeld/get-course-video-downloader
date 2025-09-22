#!/usr/bin/env python3
"""
Script for downloading segmented video from CDN and combining them into a single mp4 video file.
"""

import os
import sys
import requests
import argparse
import logging
import json
import re
import base64
from urllib.parse import urlparse, parse_qs, urlencode, urlunparse, urljoin
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
import time
from typing import Optional, List, Dict, Tuple
import subprocess
import shutil

try:
    from tqdm import tqdm
    TQDM_AVAILABLE = True
except ImportError:
    TQDM_AVAILABLE = False
    print("⚠️  Install tqdm to see progress: pip install tqdm")


class VideoDownloader:
    def __init__(self, base_url: str, output_dir: str = "segments", max_workers: int = 8, start_segment: Optional[int] = None):
        self.base_url = base_url
        self.output_dir = Path(output_dir)
        self.max_workers = max_workers
        self.session = requests.Session()
        
        # Set headers to bypass blocking
        self.session.headers.update({
            'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36',
            'Accept': '*/*',
            'Accept-Language': 'ru-RU,ru;q=0.9,en;q=0.8',
            'Accept-Encoding': 'gzip, deflate',
            'Connection': 'keep-alive',
            'Referer': 'https://player-ua.gceuproxy.com/'  # Referer for playlist
        })
        if self.output_dir.exists() and start_segment is None:
            # Remove directory with all content
            shutil.rmtree(self.output_dir, ignore_errors=True)
        # Create directory for segments
        self.output_dir.mkdir(exist_ok=True)
        
        # Parse URL
        self.base_url_parts = self._parse_base_url(base_url)
        
    def _parse_base_url(self, url: str) -> Dict:
        """Parse URL to extract base components"""
        parsed = urlparse(url)
        path_parts = parsed.path.strip('/').split('/')
        
        # Extract segment number from URL
        segment_part = path_parts[-1]  # for example "451.bin"
        segment_number = int(segment_part.replace('.bin', ''))
        
        # Base path without segment number
        base_path = '/'.join(path_parts[:-1]) + '/'
        
        # Parse parameters
        params = parse_qs(parsed.query)
        
        # Decode j parameter if exists
        j_param = None
        if 'j' in params:
            try:
                j_encoded = params['j'][0]
                # Add missing padding symbols for base64
                j_encoded += '=' * (4 - len(j_encoded) % 4)
                j_decoded = base64.b64decode(j_encoded).decode('utf-8')
                j_param = json.loads(j_decoded)
                logging.info(f"Decoded j parameter: {j_param}")
            except Exception as e:
                logging.warning(f"Unable to decode j parameter: {e}")
        
        return {
            'scheme': parsed.scheme,
            'netloc': parsed.netloc,
            'base_path': base_path,
            'current_segment': segment_number,
            'params': params,
            'j_param': j_param
        }

    def download_from_playlist(self, playlist_url: str, output_file: str, delay: float = 0.0, start_segment: Optional[int] = None, max_segments: Optional[int] = None) -> int:
        """Downloads media-playlist, parses .bin links, downloads segments with delay and combines them into a single MP4 file."""
        try:
            logging.info("Downloading media-playlist...")
            resp = self.session.get(playlist_url, timeout=30)
            resp.raise_for_status()
            text = resp.text

            if not text.lstrip().startswith('#EXTM3U'):
                logging.error("Received not M3U8 playlist")
                return 1

            # Save playlist as is
            playlist_raw_path = self.output_dir / 'playlist_media.m3u8'
            with open(playlist_raw_path, 'w', encoding='utf-8') as f:
                f.write(text)
            logging.info(f"Playlist saved: {playlist_raw_path}")

            # Extract segment links (support for format with URL on the same line as #EXTINF)
            segment_urls: List[str] = re.findall(r"(https?://\S+?\.bin(?:\?\S+)?)", text)
            
            # Fallback: URL lines without hash (in case of relative paths)
            if not segment_urls:
                for line in text.splitlines():
                    s = line.strip()
                    if not s or s.startswith('#'):
                        continue
                    # If line looks like URL — add it
                    if s.startswith('http://') or s.startswith('https://'):
                        segment_urls.append(urljoin(playlist_url, s))
            if not segment_urls:
                logging.error("No segments in playlist")
                return 1

            # Limit number of segments (optional)
            if max_segments is not None:
                segment_urls = segment_urls[:max_segments]
            if start_segment is None:
                start_segment = 0
                
            segment_urls = segment_urls[start_segment:]

            logging.info(f"Found segments: {len(segment_urls)}")

            ok = 0
            total = len(segment_urls)
            progress = tqdm(total=total, desc="Downloading", unit="segment") if TQDM_AVAILABLE else None

            if self.max_workers and self.max_workers > 1:
                # Parallel download
                def _download_one(pair: Tuple[int, str]) -> Tuple[int, bool, str]:
                    idx, url = pair
                    filename = f"{idx+start_segment:03d}.bin"
                    filepath = self.output_dir / filename
                    if filepath.exists() and filepath.stat().st_size > 0:
                        return idx, True, "exists"
                    # If necessary, you can slightly slow down the start of tasks
                    if delay and delay > 0:
                        time.sleep(delay)
                    for attempt in range(3):
                        try:
                            r = self.session.get(url, timeout=30, stream=True)
                            r.raise_for_status()
                            with open(filepath, 'wb') as out:
                                for chunk in r.iter_content(chunk_size=8192):
                                    if chunk:
                                        out.write(chunk)
                            if filepath.stat().st_size > 0:
                                return idx, True, "ok"
                            else:
                                return idx, False, "empty"
                        except Exception as e:
                            if attempt < 2:
                                time.sleep(1.0 * (attempt + 1))
                                continue
                            return idx, False, str(e)

                items = list(enumerate(segment_urls))
                from concurrent.futures import ThreadPoolExecutor
                with ThreadPoolExecutor(max_workers=self.max_workers) as ex:
                    futures = {ex.submit(_download_one, it): it[0] for it in items}
                    for fut in as_completed(futures):
                        idx, success, msg = fut.result()
                        if success:
                            ok += 1
                        else:
                            logging.warning(f"Segment {idx} not downloaded: {msg}")
                        if progress:
                            progress.update(1)
                if progress:
                    progress.close()
                logging.info(f"Downloaded segments: {ok}/{total}")
            else:
                # Sequential download with delay between requests
                for idx, url in enumerate(segment_urls):
                    filename = f"{idx+start_segment:03d}.bin"
                    filepath = self.output_dir / filename
                    if filepath.exists() and filepath.stat().st_size > 0:
                        ok += 1
                        if progress:
                            progress.update(1)
                        if delay > 0 and idx < total - 1:
                            time.sleep(delay)
                        continue

                    success = False
                    for attempt in range(3):
                        try:
                            r = self.session.get(url, timeout=30, stream=True)
                            r.raise_for_status()
                            with open(filepath, 'wb') as out:
                                for chunk in r.iter_content(chunk_size=8192):
                                    if chunk:
                                        out.write(chunk)
                            if filepath.stat().st_size > 0:
                                success = True
                                ok += 1
                                break
                            else:
                                logging.warning(f"Empty file: {filename}")
                        except Exception as e:
                            logging.warning(f"[{idx}/{total}] Error: {e} (attempt {attempt+1}/3)")
                            time.sleep(1.0 * (attempt + 1))

                    if progress:
                        progress.update(1)
                    if delay > 0 and idx < total - 1:
                        time.sleep(delay)

                    if not success:
                        logging.warning(f"Segment {idx} not downloaded")

                if progress:
                    progress.close()
                logging.info(f"Downloaded segments: {ok}/{total}")

            if ok == 0:
                return 1

            # Combine and convert
            try:
                temp_ts = self.output_dir / 'combined_temp.ts'
                with open(temp_ts, 'wb') as out:
                    for i in range(start_segment, start_segment + total):
                        part = self.output_dir / f"{i:03d}.bin"
                        if part.exists() and part.stat().st_size > 0:
                            with open(part, 'rb') as inp:
                                out.write(inp.read())
                cmd2 = [
                    'ffmpeg',
                    '-loglevel', 'error',
                    '-fflags', '+genpts',
                    '-err_detect', 'ignore_err',
                    '-i', str(temp_ts),
                    '-c', 'copy',
                    '-bsf:a', 'aac_adtstoasc',
                    '-y',
                    output_file
                ]
                logging.debug(f"Combining video: {' '.join(cmd2)}")
                subprocess.run(cmd2, check=True)
                logging.info(f"Done: {output_file}")
                return 0
            except Exception as e:
                logging.error(f"Failed to combine video from segments: {e}")
                return 1
        except Exception as e:
            logging.error(f"Playlist error: {e}")
            return 1
    
    def _build_segment_url(self, segment_number: int) -> str:
        """Build URL for specific segment"""
        # Simply replace segment number in path, leaving all parameters unchanged
        original_url = self.base_url
        
        # Extract path and replace only file number
        parsed = urlparse(original_url)
        path_parts = parsed.path.split('/')
        # Replace last part (e.g. "0.bin" -> "1.bin")
        path_parts[-1] = f"{segment_number}.bin"
        new_path = '/'.join(path_parts)
        
        # Build URL with new path
        url = urlunparse((
            parsed.scheme,
            parsed.netloc,
            new_path,
            parsed.params,
            parsed.query,  # Save all parameters as is
            parsed.fragment
        ))
        
        return url
    
    def _download_segment(self, segment_number: int, max_retries: int = 3) -> Tuple[int, bool, str]:
        """Downloading one segment"""
        url = self._build_segment_url(segment_number)
        filename = f"{segment_number:03d}.bin"
        filepath = self.output_dir / filename
        
        # If file already exists, skip
        if filepath.exists():
            file_size = filepath.stat().st_size
            if file_size > 0:
                return segment_number, True, f"Already exists ({file_size} bytes)"
        
        for attempt in range(max_retries):
            try:
                response = self.session.get(url, timeout=30, stream=True)
                response.raise_for_status()
                
                # Check that this is really video data
                content_type = response.headers.get('content-type', '')
                content_length = response.headers.get('content-length')
                
                if response.status_code == 200:
                    with open(filepath, 'wb') as f:
                        for chunk in response.iter_content(chunk_size=8192):
                            if chunk:
                                f.write(chunk)
                    
                    file_size = filepath.stat().st_size
                    if file_size > 0:
                        return segment_number, True, f"Downloaded ({file_size} bytes)"
                    else:
                        return segment_number, False, "Empty file"
                
            except requests.exceptions.HTTPError as e:
                if response.status_code == 404:
                    return segment_number, False, f"Segment not found (404)"
                elif response.status_code == 403:
                    return segment_number, False, f"Access denied (403)"
                else:
                    error_msg = f"HTTP error {response.status_code}"
                    if attempt < max_retries - 1:
                        logging.debug(f"Segment {segment_number}, attempt {attempt + 1}: {error_msg}")
                        time.sleep(1 * (attempt + 1))  # Exponential delay
                        continue
                    return segment_number, False, error_msg
                    
            except requests.exceptions.Timeout:
                error_msg = f"Timeout"
                if attempt < max_retries - 1:
                    logging.debug(f"Segment {segment_number}, attempt {attempt + 1}: {error_msg}")
                    time.sleep(2 * (attempt + 1))
                    continue
                return segment_number, False, error_msg
                
            except Exception as e:
                error_msg = f"Error: {str(e)}"
                if attempt < max_retries - 1:
                    logging.debug(f"Segment {segment_number}, attempt {attempt + 1}: {error_msg}")
                    time.sleep(1 * (attempt + 1))
                    continue
                return segment_number, False, error_msg
        
        return segment_number, False, "All attempts exhausted"
    
    def download_range(self, start: int, end: int | None, auto_detect_end: bool = True) -> Dict:
        """Downloading range of segments"""
        
        if auto_detect_end and end is None:
            logging.info("Autodetection of last segment...")
            end = self._detect_last_segment(start)
            if end is None:
                logging.error("Unable to determine last segment")
                return {"success": False, "error": "Unable to determine range"}
        
        total_segments = end - start + 1
        logging.info(f"Downloading segments from {start} to {end} ({total_segments} files)")
        
        success_count = 0
        failed_segments = []
        
        # Progress bar
        if TQDM_AVAILABLE:
            progress = tqdm(total=total_segments, desc="Downloading", unit="segment")
        else:
            progress = None
            print(f"Starting download of {total_segments} segments...")
        
        # Parallel download
        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            # Start all tasks
            future_to_segment = {
                executor.submit(self._download_segment, i): i 
                for i in range(start, end + 1)
            }
            
            # Process results as they complete
            for future in as_completed(future_to_segment):
                segment_num, success, message = future.result()
                
                if success:
                    success_count += 1
                    if not TQDM_AVAILABLE and success_count % 10 == 0:
                        print(f"Downloaded {success_count}/{total_segments} segments")
                else:
                    failed_segments.append((segment_num, message))
                    logging.warning(f"Segment {segment_num}: {message}")
                
                if progress:
                    progress.update(1)
                    progress.set_postfix({"Success": success_count, "Errors": len(failed_segments)})
        
        if progress:
            progress.close()
        
        # Results
        result = {
            "success": True,
            "total_segments": total_segments,
            "downloaded": success_count,
            "failed": len(failed_segments),
            "failed_segments": failed_segments,
            "output_dir": str(self.output_dir)
        }
        
        logging.info(f"Done: {success_count}/{total_segments} segments downloaded")
        if failed_segments:
            logging.warning(f"Failed downloads: {len(failed_segments)}")
        
        return result
    
    def _detect_last_segment(self, start: int, max_check: int = 50) -> Optional[int]:
        """Autodetection of last available segment"""
        logging.info("Determination of last available segment...")
        
        # First check current segment from URL as upper boundary
        current_segment = self.base_url_parts['current_segment']
        logging.info(f"Checking segment {current_segment} as possible last...")
        
        _, success, _ = self._download_segment(current_segment)
        if success:
            # Current segment is available, this is probably last or close to last
            logging.info(f"Segment {current_segment} is available, using it as final point")
            return current_segment
        
        # If current segment is not available, search backward
        logging.info(f"Segment {current_segment} is not available, searching backward...")
        
        # Check in reverse order from current_segment
        for i in range(current_segment - 1, max(start - 1, current_segment - max_check), -1):
            _, success, message = self._download_segment(i)
            if success:
                logging.info(f"Found last available segment: {i}")
                return i
            
            if i % 10 == 0:
                logging.debug(f"Checked up to segment {i}...")
        
        logging.warning("Unable to automatically determine last segment")
        return None
    
    def cleanup_empty_files(self) -> int:
        """Deleting empty or damaged files"""
        removed_count = 0
        for file_path in self.output_dir.glob("*.bin"):
            if file_path.stat().st_size == 0:
                file_path.unlink()
                removed_count += 1
                logging.info(f"Removed empty file: {file_path.name}")
        return removed_count


def setup_logging(verbose: bool = False):
    """Logging setup"""
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format='%(asctime)s - %(levelname)s - %(message)s',
        datefmt='%H:%M:%S'
    )


def _read_urls_from_file(path: str) -> List[Tuple[Optional[str], Optional[str]]]:
    """Reading list of URLs from text file, skipping empty lines and comments."""
    urls: List[Tuple[Optional[str], Optional[str]]] = []
    try:
        with open(path, 'r', encoding='utf-8') as f:
            for line in f:
                s = line.strip()
                if not s:
                    urls.append((None, None))
                    continue
                if s.startswith('#') or s.startswith('//'):
                    continue
                urls.append(list(s.split(';')))
    except FileNotFoundError:
        logging.error(f"File not found: {path}")
        return []
    except Exception as e:
        logging.error(f"Unable to read file {path}: {e}")
        return []
    return urls


def process_list_mode(list_file: str, args) -> int:
    """Batch download: reads list of URLs and downloads each, numbering output files."""
    logging.info("=== Batch mode: download from list ===")
    logging.info(f"List file: {list_file}")

    urls = _read_urls_from_file(list_file)
    if not urls:
        logging.error("List file is empty or contains invalid data")
        return 1

    total = len(urls)
    failures = 0
    pattern: str = getattr(args, 'output_pattern', None) or "video_{}.mp4"

    for idx, (title, url) in enumerate(urls, start=1):
        segments_dir = f"{args.output_dir}_{title}"

        # Preparation of the final file name
        output_file = f"{title}.mp4"

        if not url:
            logging.error(f"[{idx}/{total}] URL not found, skipping")
            continue

        logging.info(f"[{idx}/{total}] Starting download")
        logging.info(f"URL: {url}")
        logging.info(f"Segments folder: {segments_dir}")
        logging.info(f"Output file: {output_file}")

        try:
            downloader = VideoDownloader(
                base_url=url,
                output_dir=segments_dir,
                max_workers=args.workers,
                start_segment=args.start_segment,
            )

            rc = downloader.download_from_playlist(
                url,
                output_file,
                delay=args.delay,
                start_segment=args.start_segment,
                max_segments=args.max_segments
            )

            if rc != 0:
                failures += 1
                logging.error(f"[{idx}/{total}] Download error")
            else:
                logging.info(f"[{idx}/{total}] Done: {output_file}")

        except KeyboardInterrupt:
            logging.info("\n⏹️  Download interrupted by user")
            return 130
        except Exception as e:
            failures += 1
            logging.error(f"[{idx}/{total}] Unexpected error: {e}")

    logging.info(f"Result: successfully {total - failures}/{total}, errors {failures}")
    return 0 if failures == 0 else 1


def main():
    parser = argparse.ArgumentParser(
        description="Downloading from media-playlist: download M3U8, parse .bin, delay, build MP4",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples of usage:
  Single download:
    %(prog)s "https://player-ua.gceuproxy.com/api/playlist/media/.../360?..." -o ./segments_360 -f out_360.mp4 --delay 0.2

  Batch download from file:
    %(prog)s -L download_list.txt -o segments -p "video_{:03d}.mp4" -w 8
        """
    )
    
    parser.add_argument(
        "url",
        nargs='?',
        help="URL media-playlist (M3U8). Not specify when using -L/--list-file"
    )
    
    parser.add_argument(
        "--output-dir", "-o",
        default="segments",
        help="Directory for saving segments (default: segments)"
    )
    
    parser.add_argument(
        "--output-file", "-f",
        default="output.mp4",
        help="Name of the final MP4 (default: output.mp4)"
    )

    parser.add_argument(
        "--list-file", "-L",
        help="Path to file with list of URLs (one per line) for batch download"
    )

    parser.add_argument(
        "--output-pattern", "-p",
        default="video_{:03d}.mp4",
        help="Template name of the output file for batch mode (python format). Example: 'video_{:03d}.mp4'"
    )

    parser.add_argument(
        "--delay", "-d",
        type=float,
        default=0.0,
        help="Delay (sec) between downloading segments"
    )

    parser.add_argument(
        "--max-segments", "-m",
        type=int,
        help="Maximum number of segments for downloading (for test)"
    )
    
    parser.add_argument(
        "--workers", "-w",
        type=int,
        default=1,
        help="Number of parallel downloads (1 = sequentially)"
    )
    
    parser.add_argument(
        "--start-segment", "-s",
        type=int,
        help="Initial segment number for downloading"
    )
    
    parser.add_argument(
        "--auto-combine",
        action="store_true",
        help="Automatically combine segments into video after downloading"
    )
    
    parser.add_argument(
        "--verbose", "-v",
        action="store_true",
        help="Detailed output"
    )
    
    args = parser.parse_args()
    
    # Logging setup
    setup_logging(args.verbose)
    
    # Batch mode
    if args.list_file:
        return process_list_mode(args.list_file, args)

    # Single mode
    if not args.url:
        logging.error("URL not specified. Either specify positional URL, or use -L/--list-file")
        parser.print_help()
        return 2

    logging.info("=== Starting download from media-playlist ===")
    logging.info(f"URL: {args.url}")
    
    try:
        # Create downloader
        downloader = VideoDownloader(
            base_url=args.url,
            output_dir=args.output_dir,
            max_workers=args.workers,
            start_segment=args.start_segment,
        )
        
        rc = downloader.download_from_playlist(
            args.url,
            args.output_file,
            delay=args.delay,
            start_segment=args.start_segment,
            max_segments=args.max_segments
        )
        return rc
        
    except KeyboardInterrupt:
        logging.info("\n⏹️  Download interrupted by user")
        return 130
    except Exception as e:
        logging.error(f"❌ Critical error: {e}")
        if args.verbose:
            import traceback
            traceback.print_exc()
        return 1


if __name__ == "__main__":
    exit(main())

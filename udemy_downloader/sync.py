"""Course sync: the .sync-manifest.json file, the sync diff and numbering-shift resolution."""

import json
import logging
import re
import time
from pathlib import Path

from pathvalidate import sanitize_filename

from udemy_downloader.constants import LOGGER_NAME
from udemy_downloader.utils import deEmojify, get_video_duration

logger = logging.getLogger(LOGGER_NAME)

DURATION_TOLERANCE = 2  # seconds


def is_download_complete(filepath) -> bool:
    """Check if a download is complete (not broken/interrupted).

    Returns True only if the file exists, has no .aria2 control file
    (which indicates an interrupted aria2c download) and is larger than
    10KB for media files (catches truncated/empty files)."""
    filepath = Path(filepath)
    if not filepath.is_file():
        return False

    aria2_file = Path(str(filepath) + ".aria2")
    if aria2_file.exists():
        logger.info(
            "      > Found incomplete download (aria2 control file), will re-download"
        )
        try:
            filepath.unlink()
            aria2_file.unlink()
        except OSError:
            pass
        return False

    min_size = 10 * 1024  # 10KB
    if filepath.suffix.lower() in (".mp4", ".mkv", ".webm", ".pdf"):
        if filepath.stat().st_size < min_size:
            logger.info(
                f"      > Found broken download ({filepath.stat().st_size} bytes), will re-download"
            )
            try:
                filepath.unlink()
            except OSError:
                pass
            return False

    return True


def find_shifted_file(chapter_dir: Path, expected_path: Path):
    """Search chapter_dir for a file whose title (ignoring numeric prefix)
    matches the expected lecture title. Example: expected '007 Cluster
    Architecture.mp4' might match '008 Cluster Architecture.mp4' on disk."""
    if not chapter_dir.is_dir():
        return None

    expected_base = expected_path.name.rsplit(".", 1)[0]
    ext = expected_path.suffix.lower()

    m = re.match(r"^\d{3}\s+(.*)$", expected_base)
    if not m:
        return None
    title_without_prefix = m.group(1)

    for candidate in chapter_dir.iterdir():
        if not candidate.is_file():
            continue
        if candidate.suffix.lower() != ext:
            continue
        cand_base = candidate.name.rsplit(".", 1)[0]
        cm = re.match(r"^\d{3}\s+(.*)$", cand_base)
        if cm and cm.group(1) == title_without_prefix:
            return candidate

    return None


class SyncManager:
    """Owns parsed_data's sync metadata and the .sync-manifest.json file."""

    def __init__(
        self,
        parsed_data: dict,
        download_dir: Path,
        vid_ext: str = ".mp4",
        lang: str | None = None,
        download_captions: bool = False,
        download_quizzes: bool = False,
        dry_run: bool = False,
        dry_run_items: list | None = None,
        chapter_filter: set | None = None,
        lecture_filter: set | None = None,
    ):
        self.parsed_data = parsed_data
        self.download_dir = Path(download_dir)
        self.vid_ext = vid_ext
        self.lang = lang
        self.download_captions = download_captions
        self.download_quizzes = download_quizzes
        self.dry_run = dry_run
        self.dry_run_items = dry_run_items if dry_run_items is not None else []
        self.chapter_filter = chapter_filter
        self.lecture_filter = lecture_filter

    # ------------------------------------------------------------------
    # manifest file
    # ------------------------------------------------------------------

    def manifest_path(self, course_dir: Path) -> Path:
        return Path(course_dir) / ".sync-manifest.json"

    def load_manifest(self, course_dir: Path) -> dict:
        manifest_file = self.manifest_path(course_dir)
        if manifest_file.is_file():
            try:
                with open(manifest_file, "r", encoding="utf-8") as f:
                    return json.load(f)
            except (json.JSONDecodeError, OSError) as e:
                logger.warning(f"> Could not load sync manifest: {e}")
        return {}

    def save_manifest(self, course_dir: Path):
        """Save the full parsed_data + sync metadata to .sync-manifest.json."""
        if self.dry_run:
            return
        try:
            data = {
                "synced_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                # never persist the bearer token to disk
                **{
                    key: value
                    for key, value in self.parsed_data.items()
                    if key != "bearer_token"
                },
            }
            self.manifest_path(course_dir).parent.mkdir(parents=True, exist_ok=True)
            with open(self.manifest_path(course_dir), "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, default=str)
            logger.debug("> Sync manifest saved.")
        except OSError as e:
            logger.warning(f"> Could not save sync manifest: {e}")

    def update_manifest_lecture(self, course_dir: Path, lecture_id, local_path: str):
        """After a lecture is downloaded, measure its local duration via ffprobe
        and update the matching lecture entry in parsed_data, then re-save."""
        if self.dry_run:
            return
        duration = get_video_duration(local_path)
        for chapter in self.parsed_data.get("chapters", []):
            for lec in chapter.get("lectures", []):
                # ids may arrive as str (DRM flow) while parsed_data stores ints
                if str(lec.get("id")) == str(lecture_id):
                    lec["local_duration_sec"] = duration
                    lec["local_path"] = str(Path(local_path).relative_to(self.download_dir))
                    break
        self.save_manifest(course_dir)

    def manifest_entry_by_path(self, course_dir: Path, relative_path: str):
        for lec in self._manifest_lectures(self.load_manifest(course_dir)):
            if lec.get("local_path") == relative_path:
                return lec
        return None

    def manifest_entry_by_asset_id(self, course_dir: Path, asset_id):
        for lec in self._manifest_lectures(self.load_manifest(course_dir)):
            if lec.get("asset_id") == asset_id:
                return lec
        return None

    def update_manifest_path(self, course_dir: Path, old_relative_path: str, new_relative_path: str):
        """Update the local_path of a lecture in the sync manifest after a rename."""
        if self.dry_run:
            return
        manifest_file = self.manifest_path(course_dir)
        manifest = self.load_manifest(course_dir)
        updated = False
        for lec in self._manifest_lectures(manifest):
            if lec.get("local_path") == old_relative_path:
                lec["local_path"] = new_relative_path
                updated = True
                break
        if updated:
            try:
                with open(manifest_file, "w", encoding="utf-8") as f:
                    json.dump(manifest, f, indent=2, default=str)
            except OSError as e:
                logger.warning(f"> Could not update manifest path: {e}")

    @staticmethod
    def _manifest_lectures(manifest: dict):
        for ch in manifest.get("chapters", []):
            yield from ch.get("lectures", [])

    # ------------------------------------------------------------------
    # sync diff
    # ------------------------------------------------------------------

    def _captions_missing(self, title: str, chapter_dir: Path, lec: dict | None = None) -> bool:
        if not self.download_captions or not self.lang or self.lang == "all":
            return False
        if lec is not None and not lec.get("has_captions", True):
            # lectures without caption tracks can't be missing captions
            return False
        return any(
            not (chapter_dir / f"{sanitize_filename(title)}_{l.strip()}.srt").is_file()
            for l in self.lang.split(",")
        )

    def _find_local_file(self, title: str, ch_dir: Path, lec: dict | None = None) -> Path | None:
        """Locate an already-downloaded file for a lecture, checking (in order):
        the manifest's recorded path, the configured video extension, and the
        legacy .mp4 name (for libraries downloaded before the mkv setting).
        Heals lec['local_path'] when the file is found by filename, so the
        next save_manifest re-persists the recorded path."""
        found: Path | None = None
        if lec is not None and lec.get("local_path"):
            p = self.download_dir / lec["local_path"]
            if p.is_file():
                found = p
        if found is None:
            for ext in (self.vid_ext, ".mp4"):
                p = ch_dir / sanitize_filename(deEmojify(title + ext))
                if p.is_file():
                    found = p
                    break
        if found is not None and lec is not None and lec.get("local_path") != str(found.relative_to(self.download_dir)):
            lec["local_path"] = str(found.relative_to(self.download_dir))
        return found

    def sync_course(self, course_dir: Path) -> list[dict]:
        """
        Compare the fresh API lecture list against the local sync manifest and disk.
        Returns a list of lecture dicts that need to be (re-)downloaded.

        Detection tiers:
          A) Local file missing                          -> NEW / renamed
          B) File exists + manifest has asset_id entry   -> check duration
          C) File exists, no manifest                    -> title/asset_id + duration heuristic
        """
        manifest = self.load_manifest(course_dir)

        manifest_by_asset: dict = {}
        manifest_by_title: dict = {}
        if "chapters" in manifest:
            for ch in manifest["chapters"]:
                ch_index = ch.get("chapter_index")
                if self.chapter_filter is not None and ch_index is not None \
                        and int(ch_index) not in self.chapter_filter:
                    continue
                for lec in ch.get("lectures", []):
                    aid = lec.get("asset_id")
                    if aid:
                        manifest_by_asset[aid] = lec
                    title = lec.get("lecture_title", "")
                    if title:
                        manifest_by_title[title] = lec

        # Backfill the in-memory parsed_data from the manifest so recorded fields
        # (local_path, local_duration_sec) survive: parsed_data starts every run
        # with local_path=None, and save_manifest persists whatever is in memory,
        # which would otherwise wipe the recorded paths every run.
        for chapter in self.parsed_data.get("chapters", []):
            for lec in chapter.get("lectures", []):
                aid = lec.get("asset_id")
                m_entry = manifest_by_asset.get(aid) if aid else None
                if m_entry is None:
                    m_entry = manifest_by_title.get(lec.get("lecture_title", ""))
                if m_entry is None:
                    continue
                if not lec.get("local_path") and m_entry.get("local_path"):
                    lec["local_path"] = m_entry.get("local_path")
                if not lec.get("local_duration_sec") and m_entry.get("local_duration_sec"):
                    lec["local_duration_sec"] = m_entry.get("local_duration_sec")

        new_count = replaced_count = updated_count = unchanged_count = removed_count = 0
        api_asset_ids = set()
        to_download = []

        for chapter in self.parsed_data.get("chapters", []):
            chapter_title = chapter.get("chapter_title", "")
            chapter_index = chapter.get("chapter_index")

            # respect the --chapter filter, same as the download loop
            if self.chapter_filter is not None and chapter_index is not None \
                    and int(chapter_index) not in self.chapter_filter:
                continue

            ch_dir = Path(course_dir) / chapter_title

            for lec in chapter.get("lectures", []):
                clazz = lec.get("_class")
                title = lec.get("lecture_title", "")

                # respect --lecture without falsely reporting filtered
                # lectures as removed from the API
                lecture_index = lec.get("lecture_index")
                if (
                    self.lecture_filter is not None
                    and lecture_index is not None
                    and int(lecture_index) not in self.lecture_filter
                ):
                    if lec.get("asset_id"):
                        api_asset_ids.add(lec["asset_id"])
                    continue

                if clazz in ("quiz", "role-play"):
                    if not self.download_quizzes:
                        continue
                    quiz_path = ch_dir / sanitize_filename(title + ".html")
                    if not quiz_path.is_file():
                        logger.info(f"  [NEW]      {title}")
                        new_count += 1
                        lec["_sync_reason"] = "new"
                        to_download.append(lec)
                    else:
                        logger.debug(f"  [UNCHANGED] {title}")
                        unchanged_count += 1
                    continue

                asset_id = lec.get("asset_id")
                if asset_id:
                    api_asset_ids.add(asset_id)

                asset = (lec.get("data") or {}).get("asset") or {}
                has_video = bool(
                    lec.get("sources_count")
                    or lec.get("video_sources")
                    or asset.get("stream_urls")
                    or asset.get("media_sources")
                )
                if not has_video:
                    # Non-video: article or asset-only. Check via manifest asset_id only.
                    if asset_id and asset_id in manifest_by_asset:
                        # manifest entries exist before download completes,
                        # so verify local_path is set (i.e. file was actually downloaded)
                        m_entry = manifest_by_asset[asset_id]
                        m_local = m_entry.get("local_path")
                        if (m_local and (self.download_dir / m_local).is_file()) \
                                or self._find_local_file(title, ch_dir, lec):
                            if self._captions_missing(title, ch_dir, lec):
                                logger.info(f"  [UPDATED]  {title} (missing captions)")
                                updated_count += 1
                                lec["_sync_reason"] = "missing_captions"
                                to_download.append(lec)
                            else:
                                unchanged_count += 1
                        else:
                            logger.info(f"  [NEW]      {title}")
                            new_count += 1
                            lec["_sync_reason"] = "new"
                            to_download.append(lec)
                    elif title in manifest_by_title:
                        old_asset_id = manifest_by_title[title].get("asset_id")
                        if old_asset_id and old_asset_id != asset_id:
                            logger.info(f"  [REPLACED] {title}")
                            replaced_count += 1
                            lec["_sync_reason"] = "replaced"
                            to_download.append(lec)
                        else:
                            m_entry = manifest_by_title[title]
                            m_local = m_entry.get("local_path")
                            if (m_local and (self.download_dir / m_local).is_file()) \
                                    or self._find_local_file(title, ch_dir, lec):
                                if self._captions_missing(title, ch_dir, lec):
                                    logger.info(f"  [UPDATED]  {title} (missing captions)")
                                    updated_count += 1
                                    lec["_sync_reason"] = "missing_captions"
                                    to_download.append(lec)
                                else:
                                    unchanged_count += 1
                            else:
                                logger.info(f"  [NEW]      {title}")
                                new_count += 1
                                lec["_sync_reason"] = "new"
                                to_download.append(lec)
                    else:
                        if self._find_local_file(title, ch_dir, lec):
                            logger.debug(f"  [UNCHANGED] {title} (on disk, no manifest entry)")
                            unchanged_count += 1
                        else:
                            logger.info(f"  [NEW]      {title}")
                            new_count += 1
                            lec["_sync_reason"] = "new"
                            to_download.append(lec)
                    continue

                api_duration = lec.get("api_duration_sec")
                local_path = ch_dir / sanitize_filename(deEmojify(title + self.vid_ext))

                # CASE A: file does not exist locally under vid_ext; fall back to
                # the manifest path and the legacy .mp4 name before calling it new
                if not local_path.is_file():
                    fallback = self._find_local_file(title, ch_dir, lec)
                    if fallback is not None:
                        local_path = fallback
                    else:
                        logger.info(f"  [NEW]      {title}")
                        new_count += 1
                        lec["_sync_reason"] = "new"
                        to_download.append(lec)
                        continue

                # CASE B: file exists + we have a manifest entry for this asset_id
                if asset_id and asset_id in manifest_by_asset:
                    # same asset_id, check duration drift
                    local_dur = get_video_duration(str(local_path))
                    if (
                        api_duration is not None
                        and local_dur is not None
                        and abs(api_duration - local_dur) > DURATION_TOLERANCE
                    ):
                        logger.info(
                            f"  [UPDATED]  {title}  "
                            f"(API: {api_duration}s | local: {local_dur:.1f}s)"
                        )
                        updated_count += 1
                        lec["_sync_reason"] = "updated"
                        to_download.append(lec)
                    else:
                        if self._captions_missing(title, ch_dir, lec):
                            logger.info(f"  [UPDATED]  {title} (missing captions)")
                            updated_count += 1
                            lec["_sync_reason"] = "missing_captions"
                            to_download.append(lec)
                        else:
                            logger.debug(f"  [UNCHANGED] {title}")
                            unchanged_count += 1
                    continue

                # CASE C: file exists but no manifest entry for this asset_id
                # Check if title exists in manifest with different asset_id = re-uploaded
                if title in manifest_by_title:
                    old_asset_id = manifest_by_title[title].get("asset_id")
                    if old_asset_id and old_asset_id != asset_id:
                        logger.info(
                            f"  [REPLACED] {title}  "
                            f"(old asset: {old_asset_id} -> new: {asset_id})"
                        )
                        replaced_count += 1
                        lec["_sync_reason"] = "replaced"
                        to_download.append(lec)
                        continue

                # duration heuristic for unknown files
                local_dur = get_video_duration(str(local_path))
                if (
                    api_duration is not None
                    and local_dur is not None
                    and abs(api_duration - local_dur) > DURATION_TOLERANCE
                ):
                    logger.info(
                        f"  [POSSIBLY UPDATED] {title}  "
                        f"(API: {api_duration}s | local: {local_dur:.1f}s)"
                    )
                    updated_count += 1
                    lec["_sync_reason"] = "updated"
                    to_download.append(lec)
                else:
                    if self._captions_missing(title, ch_dir, lec):
                        logger.info(f"  [UPDATED]  {title} (missing captions)")
                        updated_count += 1
                        lec["_sync_reason"] = "missing_captions"
                        to_download.append(lec)
                    else:
                        logger.debug(f"  [UNCHANGED] {title}")
                        unchanged_count += 1

        # Detect lectures removed from the API
        for stored_asset_id, entry in manifest_by_asset.items():
            if stored_asset_id not in api_asset_ids:
                logger.warning(
                    f"  [REMOVED]  '{entry.get('lecture_title')}' — no longer in API. Local file kept."
                )
                removed_count += 1

        # Print summary
        course_title = self.parsed_data.get("title", "Course")
        logger.info("=========================================================================")
        logger.info(f"  Sync report for: {course_title}")
        logger.info(f"  {'NEW':<20}: {new_count:>4}  -> auto-download")
        if replaced_count:
            logger.info(f"  {'REPLACED':<20}: {replaced_count:>4}  -> auto-download")
        logger.info(f"  {'UPDATED':<20}: {updated_count:>4}  -> auto-download")
        logger.info(f"  {'UNCHANGED':<20}: {unchanged_count:>4}  -> skip")
        logger.info(f"  {'REMOVED from API':<20}: {removed_count:>4}  -> local files kept")
        logger.info("=========================================================================")

        return to_download

    # ------------------------------------------------------------------
    # numbering shift / title rename resolution
    # ------------------------------------------------------------------

    def rename_captions_for_shift(self, old_path: Path, new_path: Path):
        """Rename caption files that share the old lecture prefix to the new prefix."""
        old_path, new_path = Path(old_path), Path(new_path)
        old_base = old_path.name.rsplit(".", 1)[0]
        new_base = new_path.name.rsplit(".", 1)[0]
        chapter_dir = old_path.parent

        for candidate in chapter_dir.iterdir():
            if not candidate.is_file():
                continue
            cand_base = candidate.name.rsplit(".", 1)[0]
            if cand_base.startswith(old_base + "_"):
                suffix = candidate.name[len(old_base):]
                new_name = new_base + suffix
                new_candidate_path = chapter_dir / new_name
                if self.dry_run:
                    logger.info(f"[DRY RUN] Would rename caption: {candidate.name} -> {new_name}")
                else:
                    try:
                        candidate.rename(new_candidate_path)
                    except OSError as e:
                        logger.warning(f"  > Failed to rename caption {candidate.name}: {e}")

    def try_resolve_numbering_shift(self, lecture: dict, chapter_dir: Path, course_dir: Path) -> bool:
        """
        If the expected lecture file is missing but an older-numbered file with
        the same title exists and has the same asset_id, treat it as a numbering
        shift (e.g. a previous lecture was removed by Udemy) and rename it.
        Falls back to title-rename detection via the manifest's old lecture_title.
        Returns True if resolved (file exists or was renamed).
        """
        lecture_title = lecture.get("lecture_title", "")
        current_asset_id = lecture.get("asset_id")

        if not current_asset_id:
            return False

        for ext in [".mp4", ".mkv", ".html"]:
            expected_path = Path(chapter_dir) / sanitize_filename(deEmojify(lecture_title + ext))
            if is_download_complete(expected_path):
                return False

            shifted = find_shifted_file(Path(chapter_dir), expected_path)
            if not shifted:
                continue

            if not is_download_complete(shifted):
                continue

            # Verify by asset_id in manifest (primary); can't verify safely without it
            manifest_entry = self.manifest_entry_by_asset_id(course_dir, current_asset_id)
            if manifest_entry:
                stored_path = manifest_entry.get("local_path")
                if stored_path:
                    stored_full = self.download_dir / stored_path
                    if stored_full != shifted and stored_full != expected_path:
                        # Manifest points somewhere else; don't trust this shifted file
                        continue
            else:
                continue

            if self.dry_run:
                logger.info(f"[DRY RUN] Would rename numbering shift: {shifted.name} -> {expected_path.name}")
                self.dry_run_items.append({
                    "type": "rename",
                    "old": str(shifted),
                    "new": str(expected_path),
                })
                self.rename_captions_for_shift(shifted, expected_path)
            else:
                logger.info(f"  > Renumbering shift detected: {shifted.name} -> {expected_path.name}")
                try:
                    shifted.rename(expected_path)
                    rel_old = str(shifted.relative_to(self.download_dir))
                    self.update_manifest_path(course_dir, rel_old, str(expected_path.relative_to(self.download_dir)))
                    self.rename_captions_for_shift(shifted, expected_path)
                except OSError as e:
                    logger.warning(f"  > Failed to rename shifted file: {e}")
                    return False

            return True

        # --- Fallback: title-rename detection via asset_id lookup ---
        # Udemy sometimes renames lectures (e.g. "Resource Limits" -> "Resource Requirements")
        # but keeps the same asset_id. Use the manifest's old lecture_title to find the old file.
        manifest_entry = self.manifest_entry_by_asset_id(course_dir, current_asset_id)
        if manifest_entry:
            old_title = manifest_entry.get("lecture_title", "")
            if old_title and old_title != lecture_title:
                for ext in [".mp4", ".mkv", ".html"]:
                    old_path = Path(chapter_dir) / sanitize_filename(deEmojify(old_title + ext))
                    if old_path.is_file() and is_download_complete(old_path):
                        expected_path = Path(chapter_dir) / sanitize_filename(deEmojify(lecture_title + ext))
                        if not expected_path.is_file():
                            if self.dry_run:
                                logger.info(f"[DRY RUN] Would rename title change: {old_path.name} -> {expected_path.name}")
                                self.dry_run_items.append({
                                    "type": "rename",
                                    "old": str(old_path),
                                    "new": str(expected_path),
                                })
                                self.rename_captions_for_shift(old_path, expected_path)
                            else:
                                logger.info(f"  > Title change detected: {old_path.name} -> {expected_path.name}")
                                try:
                                    old_path.rename(expected_path)
                                    self.update_manifest_path(
                                        course_dir,
                                        str(old_path.relative_to(self.download_dir)),
                                        str(expected_path.relative_to(self.download_dir)),
                                    )
                                    self.rename_captions_for_shift(old_path, expected_path)
                                except OSError as e:
                                    logger.warning(f"  > Failed to rename title-changed file: {e}")
                            # If the old file was MP4, this resolves the download (skip).
                            # If HTML, just do the rename but continue to allow video download.
                            if ext in [".mp4", ".mkv"]:
                                return True
                            break

        return False

    def can_resolve_numbering_shift(self, lecture: dict, chapter_dir: Path, course_dir: Path) -> bool:
        """Lightweight check: can this lecture be resolved by renaming a shifted file?"""
        lecture_title = lecture.get("lecture_title", "")
        current_asset_id = lecture.get("asset_id")
        if not current_asset_id:
            return False

        for ext in [".mp4", ".mkv", ".html"]:
            expected_path = Path(chapter_dir) / sanitize_filename(deEmojify(lecture_title + ext))
            if expected_path.is_file():
                return False

            shifted = find_shifted_file(Path(chapter_dir), expected_path)
            if not shifted or not shifted.is_file():
                continue

            manifest_entry = self.manifest_entry_by_asset_id(course_dir, current_asset_id)
            if manifest_entry:
                return True

        # Title-rename fallback: use manifest's old lecture_title to find the old file
        manifest_entry = self.manifest_entry_by_asset_id(course_dir, current_asset_id)
        if manifest_entry:
            old_title = manifest_entry.get("lecture_title", "")
            if old_title and old_title != lecture_title:
                for ext in [".mp4", ".mkv", ".html"]:
                    old_path = Path(chapter_dir) / sanitize_filename(deEmojify(old_title + ext))
                    if old_path.is_file():
                        return True

        return False

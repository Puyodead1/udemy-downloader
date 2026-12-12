"""Course packaging: zip a downloaded course directory."""

import logging
import zipfile
from pathlib import Path

from udemy_downloader.constants import LOGGER_NAME

logger = logging.getLogger(LOGGER_NAME)


def zip_course_dir(course_dir: Path, force: bool = False) -> Path:
    """Zip the course directory and return the zip path.

    The archive is written beside the course directory. When a sync manifest
    exists and the zip is at least as new as it, there is nothing to do.
    """
    course_dir = Path(course_dir)
    # append the suffix instead of replacing one: "Course v1.0" must become
    # "Course v1.0.zip", not "Course v1.zip"
    zip_path = course_dir.parent / f"{course_dir.name}.zip"

    manifest_path = course_dir / ".sync-manifest.json"
    if (
        not force
        and zip_path.is_file()
        and manifest_path.is_file()
        and zip_path.stat().st_mtime >= manifest_path.stat().st_mtime
    ):
        size_mb = zip_path.stat().st_size / 1024 / 1024
        logger.info(f"> Zip is up to date: {zip_path} ({size_mb:.1f} MB)")
        return zip_path

    logger.info(f"> Zipping course to: {zip_path}")
    files = [path for path in course_dir.rglob("*") if path.is_file()]
    total = len(files)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
        last_percent = -1
        for index, path in enumerate(files, 1):
            archive.write(path, path.relative_to(course_dir))
            percent = index * 100 // total if total else 100
            if percent % 5 == 0 and percent != last_percent:
                logger.info(f"  {index}/{total} files ({percent}%)")
                last_percent = percent

    size_mb = zip_path.stat().st_size / 1024 / 1024
    logger.info(f"> Zip created: {zip_path} ({size_mb:.1f} MB)")
    return zip_path

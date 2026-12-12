import html
import os
from pathlib import Path

from pysrt.srtitem import SubRipItem
from pysrt.srttime import SubRipTime
from webvtt import WebVTT


def _to_srt_time(timestamp):
    # start_in_seconds/end_in_seconds truncate to whole seconds, so copy each field to keep milliseconds
    return SubRipTime(
        timestamp.hours,
        timestamp.minutes,
        timestamp.seconds,
        timestamp.milliseconds,
    )


def convert(directory, filename):
    vtt_filepath = Path(directory) / f"{filename}.vtt"
    srt_filepath = Path(directory) / f"{filename}.srt"
    # Write to a temporary file first: a failed conversion must not leave a
    # zero-byte or partially written SRT that later runs treat as complete.
    temp_filepath = srt_filepath.with_name(srt_filepath.name + ".tmp")

    try:
        with open(temp_filepath, mode="w", encoding="utf-8", newline="\n") as srt:
            index = 0
            for caption in WebVTT().read(str(vtt_filepath), encoding="utf-8"):
                index += 1
                start = _to_srt_time(caption.start_time)
                end = _to_srt_time(caption.end_time)
                srt.write(
                    SubRipItem(
                        index, start, end, html.unescape(caption.text)
                    ).__str__()
                    + "\n"
                )
        if temp_filepath.stat().st_size == 0:
            raise ValueError("converted SRT is empty")
        os.replace(temp_filepath, srt_filepath)
    except Exception:
        temp_filepath.unlink(missing_ok=True)
        raise

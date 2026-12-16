from webvtt import WebVTT
import html
import os
from pysrt.srtitem import SubRipItem
from pysrt.srttime import SubRipTime


def _to_srt_time(timestamp):
    # start_in_seconds/end_in_seconds truncate to whole seconds, so copy each field to keep milliseconds
    return SubRipTime(timestamp.hours, timestamp.minutes, timestamp.seconds, timestamp.milliseconds)


def convert(directory, filename):
    vtt_filepath = os.path.join(directory, filename + ".vtt")
    srt_filepath = os.path.join(directory, filename + ".srt")
    # write to a temporary file first: a failed conversion must not leave a
    # zero-byte or partially written SRT that later runs treat as complete
    temp_filepath = srt_filepath + ".tmp"
    try:
        with open(temp_filepath, mode="w", encoding="utf8", errors="strict", newline="\n") as srt:
            index = 0
            for caption in WebVTT().read(vtt_filepath, encoding="utf-8"):
                index += 1
                start = _to_srt_time(caption.start_time)
                end = _to_srt_time(caption.end_time)
                srt.write(
                    SubRipItem(index, start, end, html.unescape(
                        caption.text)).__str__() + "\n")
        if os.path.getsize(temp_filepath) == 0:
            raise ValueError("the VTT contains no captions")
        os.replace(temp_filepath, srt_filepath)
    except Exception:
        if os.path.exists(temp_filepath):
            os.unlink(temp_filepath)
        raise
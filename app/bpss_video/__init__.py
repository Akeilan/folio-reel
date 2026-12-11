"""Video Editor: a video editor — clips on a timeline, titles, music, export to a file you can share."""
import os

VERSION = "0.20.0"
APP_NAME = "Video Editor"
APP_ID = "org.bpss.Video"
SHARE = (os.environ.get("BPSS_VIDEO_SHARE")
         or (os.path.join(os.environ["BPSS_ROOT"], "share", "bpss-video") if os.environ.get("BPSS_ROOT") else None)
         or "/usr/share/bpss-video")

# Video Editor

A straightforward video editor for Zorin OS and Ubuntu: put clips on a timeline, trim them, add
titles and music, and make a file. Part of the Basic Productivity Software Suite.

It is the newest app in the suite and the least finished. What is here works; Backlog 4 lists
what a video editor still needs.

## What's new in 0.21.0

- **More kinds of film.** Export Video now also makes MOV (for Apple and Final Cut), MKV, AVI
  (MPEG-4 and MP3, for older players) and MP4 in AV1, which is smaller than H.264 but slower to
  make. Each has a preset under the Export Video arrow; File > Export lists them all. From the
  command line, the film's name picks its kind, and `--av1` makes an AV1 MP4.
- AV1 uses SVT-AV1 where GStreamer has it (24.04 and later). On 22.04 the film is rendered
  first, then ffmpeg makes the AV1 copy, at about real-time speed.

## What's new in 0.20.0

- **One screen of several.** With more than one screen, Record Screen asks which one to record, or
  all of them together; Screen and Camera offers the same choice. It remembers your last pick. On
  Wayland the desktop asks instead, as before.

## What's new in 0.19.0

- **New name.** The package and command are now `bpss-video`. The first start copies your settings,
  recent projects, recovery copies and cache from the old folders, and moves your file-type
  defaults over. The old folders are left as they were.
- New screen and camera recordings go to **Videos/Recordings**; older ones stay where they were.

## What's new in 0.18.2

- **Ctrl+R swaps** which picture is large, even while the preview is full screen. With nothing
  selected it swaps the inset at the playhead. (0.18.1 had it on Ctrl+Q, which closes most other
  programs.)

## What's new in 0.18.0

For recording yourself at your desk with your screen beside you:

- **Screen and Camera** (Insert tab) records the screen, or one window, and your webcam at once,
  with the microphone. The two files keep step. The screen goes on the Video track and your face on
  the new **Overlay** track as an inset, grouped so they move together. You choose the corner and
  the size before you start, and can watch yourself live in the recording bar.
- **Picture in picture**: any picture on Overlay is an inset. Set its corner, size, place and border
  in Clip Settings or under Inset on the Effects tab, or drag it in the preview: inside to move it,
  a corner to size it.
- **Swap** (Ctrl+R) makes the inset the full picture and the full picture the inset: your face large and
  the screen small, or the other way round. Split the clips first to swap for part of the film.
- **Hide Picture** leaves a picture out without deleting it, so your face can come and go. Its
  sound still plays.
- **Shape**: besides 16:9, 9:16, 1:1 and 4:3, there are 4:5, 3:2 and 21:9, and Custom Shape takes
  any ratio (2.39:1, say). Each clip can **fit** the frame whole, with bars, or **fill** it, with
  the overhang cut off.

## What's new in 0.17.0

- Runs on Windows as part of Basic Productivity Software Suite's MSI: the screen, a window, the camera and the microphone record through Windows' own capture, and file addresses use Windows paths.

## What's new in 0.16.0

The known limits left after Backlog 9:

- **Export quality**: films are encoded for their quality, not held to 2 Mbit/s (WebM to
  256 kbit/s) whatever their size. A 4K export needs about 1.7 GB, down from 3.1.
- **Remove spill** in the chroma key takes the screen's green or blue off hair and clothes.
- **Phone films shot upright**: a crop works on the sides you see, in the preview and the export.
- **Speed on 22.04**: while a long clip's new speed renders, the preview plays a quick small copy
  instead of freezing partway.
- **Ripple Delete** says how much of a gap stays open when closing it would put clips on top of
  each other. Cuts inside a sped-up clip are clean.

## What's new in 0.15.0

Backlog 9: a full test of 0.14.0 with ordinary phone-style footage found 37 things, and all are
dealt with.

- **Nothing is lost**: an export is written beside its target and moved into place when it is
  whole, and never onto a file the project uses. Unsaved work is kept in a recovery copy.
- **Projects open**: with a media file missing (the clips are marked, and Find File on the bin
  puts them right), with a picture GStreamer can't hold still (BMP, TIFF, animated GIF), and a
  file that isn't a project says so.
- **Picture and sound stay together**: speed changes and Ripple Delete move later clips once;
  cuts in AAC footage are clean; crossfades cross the sound over.
- **Clip Settings** shows for a clip picked with its sound, and its keys are its own.
- **Shape**: crop and zoom keep a picture's proportions, 4:3 projects export 4:3, non-square
  pixels are drawn right.
- **WebM** exports on 22.04, a 4K export holds half the memory, and ffmpeg is now required.

## What it does

- **Media**: import video, pictures and sound; record the screen, a window, a webcam or the
  microphone straight onto the timeline, or the screen and the webcam at once.
- **Timeline**: Titles, Overlay (picture in picture), Video, Audio and Music tracks; drag to
  arrange, trim, split, ripple delete, snapping, zoom, and each clip's sound drawn as a waveform
  so a cut can be made on what you hear.
- **Groups**: Ctrl+G makes the selected clips one group — clicking one picks them all, and they
  move and trim as a single clip until Ctrl+Shift+G breaks them up.
- **Markers**: M marks this moment on the timeline, Shift+M names it and picks its colour, and
  the comma and full stop keys walk between them. Clips snap to markers, and the flags are saved
  with the project.
- **Clips**: speed, volume, fade in and out, pan and zoom (Ken Burns), crop, mute, and colour
  changes — brighter, darker, contrast, black and white — with keyframes. Slow motion and fast
  forward are rendered into a copy of the footage, so the sound keeps step with the picture to the
  sample instead of drifting a frame either way; the sound changes pitch with the speed, as tape
  does. Footage over three minutes waits for Render Correction rather than hold you up.
- **Chroma key**: key a green or blue background out of a clip, with tolerance, softness and an
  edge setting, so what is under it on the timeline shows through.
- **Steady and straighten**: take the shake out of a hand-held clip, and take the bulge or the
  pinch out of a wide or a long lens. Both have to look at the whole clip, so the app renders a
  corrected copy of the file once with ffmpeg and edits that; the preview and every export use it.
  A speed change is rendered into the same copy, and a clip whose sound sits on its own track
  renders only the half it shows.
- **Between clips**: transitions with a duration you choose.
- **Text**: titles, captions and lower thirds.
- **Subtitles**: import an .srt and it becomes captions on the Titles track, trimmed and styled
  like any clip and burned into the picture on export; write the captions back out as an .srt.
- **Sound**: a music bed that ducks under speech, and a level meter on the transport bar showing
  the output while it plays.
- **Preview**: play it at full, half or quarter size, and make small copies of big videos to edit
  through (the originals are what every export uses).
- **Export**: MP4 (H.264 or AV1), WebM, MOV, MKV or AVI, at 24, 25, 30 or 60 frames a second, in any shape: 16:9, 9:16, 1:1,
  4:3, 4:5, 3:2, 21:9 or a ratio of your own. Named
  presets pick the format and the size in one click, and several exports wait their turn and run
  one after another while you keep editing.

## Layout

| Folder | What's in it |
| --- | --- |
| `app/bpss_video` | the whole app, in Python with GTK 3; `engine.py` drives GStreamer for playback and export |
| `share` | icons and themes |
| `tests` | engine, command-line, interface and theme tests |
| `tools` | the release script |

## Building and testing

```sh
cd app && python3 -m bpss_video         # run it
python3 tests/test_engine.py            # the engine
python3 tests/test_backlog9.py          # Backlog 9, measured from rendered films
sh tests/run_ui.sh ui_backlog9.py       # Backlog 9 in the window
sh tests/run_ui.sh ui_basic.py          # the interface, on an X display
sh tests/run_ui.sh ui_steady.py         # steadying and straightening (R4-07)
sh tests/run_ui.sh ui_speed.py          # slow motion that keeps its sound in step (R5-07)
sh tests/theme_run.sh                   # desktop themes (X2-01)
sh build-deb.sh out/                    # the package
XD=95 tools/release.sh                  # everything, on the three test machines
```

Needs python3-gi, GTK 3, GStreamer (base, good, bad, libav) and ffmpeg. ffmpeg renders the copies
The app edits from: steadied, straightened and retimed footage, and a lossless copy of each film's
sound so that cuts are clean.

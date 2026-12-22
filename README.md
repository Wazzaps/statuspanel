# statuspanel

A 480x480 ESP32-S3 touch panel that shows images sent by a computer over BLE, and reports
back where it was clicked.

Needs [uv](https://docs.astral.sh/uv/), which takes care of everything Python.

    ./idf.sh flash            # build and flash, add `monitor` to see the logs
    ./client/demo.py -v       # keeps a small dashboard up to date
    ./client/desk_demo.py -v  # meetings, weather, Slack, Claude and GitHub, with made up data

The first run of `idf.sh` downloads ESP-IDF (pinned in the script) and its toolchain into
`.esp/`, about 4GB. Any other `idf.py` command works through it as well.

- `firmware/` keeps the last image compressed in PSRAM, and decompresses it again for every
  frame. The messages are described in `firmware/main/protocol/protocol.h`.
- `client/statuspanel.py` is the library: `Panel.connect()`, `panel.show(image)` and
  `panel.on_click`. `client/demo.py` is a small example of using it.
- `client/desk_demo.py` is a bigger one, with pages and lists. Its data comes from
  `client/desk_data.py`, replace that to show real things. Use `--preview DIR` to work on
  the design without a panel. The font is Nunito, see `client/fonts/OFL.txt` for its license.

When it starts, and after a minute without a touch, the desk demo shows a calm scene from `client/art.py`, with a small
statusline of what needs attention. A touch brings the rest back, and pulling down from the top of
the main page opens it, following the finger. Swipe sideways to switch to another scene.
With `--locked` there is only a lock screen and the art. The statusline is still there, but does nothing. Use `--scene NAME` and
`--idle-after SECONDS` to try it.

`IndexedImage` has 256 colors, and the panel can animate it by itself by moving colors in the palette.
It can also wipe gradually from one image to the next, see `transition` in `Panel.show()`.

Images taller than the screen can be scrolled, optionally with a header that stays in place.
The panel does that by itself, and clicks are always reported by their position in the image.

Images are compressed with heatshrink, which only sees about one row back. Flat colors and
text without anti-aliasing work best: these are a few KB and get redrawn at the full 56 fps.
Noisy images work, but take seconds to send and are redrawn slower.

A red rectangle in the top right corner means that there was no new image or keepalive
(`panel.keepalive()`) for 30 seconds, so what's on screen may be outdated.

Everything sent in both directions is encrypted with a key from `statuspanel.key`. It's created by
the first build and compiled into the firmware, so every computer that uses the panel needs a copy of
that file. Delete it, build and flash to change the key. It's stored in the flash as is, so someone
who can connect to the board's USB port can read it.

## License

[MIT](LICENSE), except for the Nunito font in `client/fonts`, which has [its own license](client/fonts/OFL.txt).

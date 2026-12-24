# statuspanel

A 480x480 ESP32-S3 touch panel that shows images sent by a computer over BLE, and reports
back where it was clicked.

These are the screens of `client/desk_demo.py`, with made up data:

| Art, when it isn't used | Main page | Meetings |
|:---:|:---:|:---:|
| <img src="docs/art.png" width="260" alt="Art, when it isn't used"> | <img src="docs/home.png" width="260" alt="Main page"> | <img src="docs/meetings.png" width="260" alt="Meetings"> |

| Slack | Claude sessions | Answering a session |
|:---:|:---:|:---:|
| <img src="docs/slack.png" width="260" alt="Slack"> | <img src="docs/claude.png" width="260" alt="Claude sessions"> | <img src="docs/session.png" width="260" alt="Answering a session"> |

| My pull requests | Reviews | Locked mode |
|:---:|:---:|:---:|
| <img src="docs/pull-requests.png" width="260" alt="My pull requests"> | <img src="docs/reviews.png" width="260" alt="Reviews"> | <img src="docs/locked.png" width="260" alt="Locked mode"> |

The art is animated. It starts from a random one, and changes every hour:

![All of the art scenes](docs/scenes.png)

Needs [uv](https://docs.astral.sh/uv/), which takes care of everything Python.

    ./idf.sh flash            # build and flash, add `monitor` to see the logs
    ./client/demo.py -v       # keeps a small dashboard up to date
    ./client/desk_demo.py -v  # meetings, weather, Claude and GitHub

The first run of `idf.sh` downloads ESP-IDF (pinned in the script) and its toolchain into
`.esp/`, about 4GB. Any other `idf.py` command works through it as well.

Both demos take `--rotate`, which turns the screen by 180 degrees together with the touch. The panel stays like that
until something connects without it. It does nothing on firmware from before this option, so flash it first.

- `firmware/` keeps the last image compressed in PSRAM, and decompresses it again for every
  frame. The messages are described in `firmware/main/protocol/protocol.h`.
- `client/statuspanel.py` is the library: `Panel.connect()`, `panel.show(image)` and
  `panel.on_click`. `client/demo.py` is a small example of using it.
- `client/desk_demo.py` is a bigger one, with pages and lists. Its data comes from
  `client/desk_data.py`, replace that to show real things. Use `--preview DIR` to work on
  the design without a panel, always with made up data. The font is Nunito, see `client/fonts/OFL.txt` for its license.

When it starts, and after a minute without a touch, the desk demo shows a calm scene from
`client/art.py`, with a small statusline of what needs attention. A touch brings the rest back, and
pulling down from the top of the main page opens it, following the finger. Swipe sideways to switch
to another scene. Use `--scene NAME` and `--idle-after SECONDS` to try it.

When the Mac is locked the art starts right away, and until it's unlocked there is only a lock screen
behind it. The statusline is still there, but does nothing. Use `--locked` to always have it like that.

The meetings are real on macOS, from the Calendar app. It asks for permission the first time, in the name of
your terminal. Without it, on a day without meetings and on other systems the meetings are hidden.

The weather is also the one of macOS, always of Tel Aviv. For another place change `LOCATION` and `COORDINATES` in
`client/desk_weather.py` before adding the shortcut. Only the Shortcuts app can get it, so run
`./client/desk_demo.py --setup-weather` once and click "Add Shortcut". Without it and on other systems
the weather is hidden. macOS shows an icon in the menu bar whenever it runs, turn off Shortcuts in
System Settings > Menu Bar > Live Activities to hide it.

The Claude sessions are the ones that run in [Herdr](https://herdr.dev), and change as soon as it knows about it.
"Done" are the ones that finished something while nobody was looking at them in Herdr.
Questions can be answered from the panel. Permissions can be given once or denied there, after showing all of what
it's for. Things like "always allow" and commands that don't fit in the terminal need the computer. "Open on computer" shows the session there. Without Herdr or without sessions they are hidden.

"My PRs" are my open pull requests on GitHub, checked every minute with its [command line tool](https://cli.github.com).
The last pushed ones are first, and the ones without a push in 2 weeks are gray and don't count as needing attention. Use `--github-org NAME` to only
show the ones of an organization or user, more than once for several. Use `--exclude-check NAME` to ignore a check in
their CI status, also more than once for several. It's the whole name as GitHub shows it, for example `"UI Tests"`, in
any case. Run `gh auth login` once. Without it or without open pull requests they are hidden.

Slack and the pull requests to review only exist with made up data, so for now they are just in the previews. To show
them anyway remove the lines in `main()` of `client/desk_demo.py` that empty `chats` and `reviews`.

To always run the desk demo in the background on macOS, install it as a LaunchAgent. The panel has to be nearby, since
it only connects to that one from then on. It takes the same options as the desk demo:

    ./launchagent/install.py --github-org NAME  # again to change the options, or after moving the repository
    ./launchagent/stop.sh                       # until the next login, for example to run the desk demo by hand
    ./launchagent/start.sh

It runs the code in this repository, so stop and start it after changing something. It asks for permissions in the name
of "Status Panel", a small app that it adds to `~/Applications`. The log is in `~/Library/Logs/statuspanel.log`.

After 60 seconds without the computer the panel hides any page but the art, until it's back.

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

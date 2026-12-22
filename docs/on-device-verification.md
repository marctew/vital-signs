# On-device verification

Findings from the first Pi (`vital-sign-desk`, Raspberry Pi 5, Raspberry Pi OS desktop, two LG ultrawides in portrait), checked on 2026-10-04. DESIGN.md marks these items **Verify on device**.

Not recorded yet: the exact OS, labwc and Chromium versions. Run `python -m agent probe` on the Pi and add them here.

## 1. Connector names

- Result: the two monitors are `HDMI-A-1` and `HDMI-A-2`, as the example config assumes.
- On this Pi `HDMI-A-1` is at 0,0 and `HDMI-A-2` at 1080,0, each 1080 x 2560 after rotation.

## 2. Rotation and position (kanshi)

- Result: works. The kanshi profile written by `deploy/install-agent.sh` is applied at boot, and the agent reads both outputs as 1080 x 2560 portrait at the configured positions.
- Not checked: whether `wlr-randr --json` is available or the agent is using its plain-text fallback. Either way detection works.

## 3. Window placement

- Result: the preferred approach works. With `placement = "xwayland"` Chromium honours `--window-position`, and the bounds read back over CDP match the output:
  `{'left': 1080, 'top': 0, 'width': 1080, 'height': 2560, 'windowState': 'fullscreen'}` and
  `{'left': 0, 'top': 0, 'width': 1080, 'height': 2560, 'windowState': 'fullscreen'}`.
- Both windows land on the correct monitor after a cold boot and after Chromium is killed.
- The `labwc-rules` fallback has not been needed and is untested on a device.

## 4. Agent start-up

- Result: works. The systemd user unit started from `~/.config/labwc/autostart` brings both screens up after a cold boot with no keyboard attached.
- The agent's log is in the system journal, not a per-user one: `journalctl --user-unit vitalsigns-agent`. `journalctl --user -u …` reports "No journal files were found".

## 5. Zoom

- Result: `zoom_method = "emulation"` works. A zoomed item fills the screen and is sharp.

## 6. wayvnc

- Result: works alongside XWayland placement, using TigerVNC Viewer. TightVNC cannot connect ("No security types supported").
- wayvnc shows one output at a time. Raspberry Pi OS runs it as a system service under the `vnc` user with its control socket at `/tmp/wayvnc/wayvncctl.sock`, writable only by that user. Switching outputs therefore needs
  `sudo -n -u vnc wayvncctl --socket=/tmp/wayvnc/wayvncctl.sock output-set <connector>`,
  which is what the dashboard's **VNC here** button makes the agent run.
- Not checked: that a site login made over VNC survives a reboot. Not needed for the current content.

## Other findings

- **Scaled screenshots flash.** `Page.captureScreenshot` with a `clip` and `scale` makes Chromium re-lay the page out, which showed on the real screens as a white flash about two seconds after each playlist switch. Capturing without clip or scale fixed it, so screenshots are full resolution.
- **Chromium cannot hide the pointer.** Under XWayland on labwc, CSS `cursor: none` does not reach the physical pointer, even after real mouse movement. The cursor is hidden at the compositor instead: `swayidle` runs `wlrctl pointer move 10000 10000` after `cursor_hide_seconds`, parking the pointer in the bottom-right corner of the layout.
- **Pictures swapped into an `<img>` pile up.** A page of Marc's that replaced seven cameras' `<img>` sources every second had its renderer at 6 GB after three days (`vital-sign-desk`, 2026-10-08). The Frigate module's pictures mode did the same thing at a slower rate; it now draws each still onto a canvas and releases it, with the `<img>` approach only as a fallback when Frigate refuses the cross-origin read. The agent also relaunches a display's Chromium when it passes `browser_memory_limit_mb` (3 GB by default).
- **A page can refuse to give a screenshot.** On the sim rig Pi (`vital-sign-rig`, one 1024 x 600 screen), SimHub's LovelyDash dashboard never answered `Page.captureScreenshot`. The agent treated the timeout as a dead browser and relaunched Chromium every 20 seconds or so. Another SimHub dashboard on the same Pi was fine. A screenshot timeout now only skips that page's screenshots for ten minutes, and a single unanswered request no longer restarts a browser that still responds. Why that page gives no frame is not known.
- **A page whose server never answers left the screen on its name.** Setting up a new Pi 5 as `vital-sign-rig` (2026-12-22), the agent was connected but showed only the display's name, with no error on the dashboard, until the state next changed. The likely cause, not confirmed from the Pi's log, is that `Page.navigate` got no answer from SimHub and the timeout dropped the whole update. The agent now gives such a page 10 seconds, reports it as failed, carries on with the rest of the playlist and any override, retries every minute, and shows the page if it answers late. Checked in headless Chromium against a server that hangs; not yet on the Pi.
- **Poll timeouts.** The agent logs "Server unreachable (timed out)" every minute or two and reconnects within a few seconds. The screens are unaffected. The Pi was on Wi-Fi at the time and is moving to Ethernet; not investigated further. Look again if it still happens on Ethernet.

## Later features

Status of everything added after v1, as of 2026-10-04. "Confirmed" means Marc reported it working on the real Pi, monitors or services. "Not confirmed" means it has only been tested off the device (automated tests, headless Chrome, or simulated data) and nobody has yet reported seeing it work for real.

| Feature | Status | Notes |
|---|---|---|
| Next / Previous | Confirmed | |
| VNC here | Confirmed | Needs `sudo -u vnc`; see section 6 |
| Idle cursor hiding | Confirmed | `swayidle` + `wlrctl` |
| Screen power off and on (`wlopm`) | Confirmed by hand | Marc ran `wlopm --off/--on` and both monitors behaved |
| Screen power schedules, multi-stage | Not confirmed | The switch at a real schedule boundary has not been reported |
| Manual power override | Not confirmed | In particular the hand-back at the next scheduled change |
| Playlists by time | Not confirmed | The switch at a real schedule boundary |
| Update all | Not confirmed | Whether each service restarts itself cleanly |
| Admin login and control token | Not confirmed | |
| Split screens | Confirmed | Grid layout and the editor were used on the real setup |
| Frame-blocking header removal in splits | Not confirmed on the Pi | Worked in desktop Chrome against a site that forbids framing |
| Clock, weather, RSS modules | Seen in use | Marc reported a fault in the clock (fixed) and asked for changes, so they run; sizes on the monitors not reviewed |
| Plex now playing | Confirmed | Against the real Plex server |
| Plex recently added, synopsis, compact layout | Not confirmed | Tested with sample posters and simulated server replies |
| Calendar module | Not confirmed | Tested with a generated calendar only |
| Frigate cameras | Confirmed | Marc reported it working against his Frigate; which of live video, pictures and one-at-a-time he used was not recorded |
| Per-display page, content previews | Not confirmed | Built and viewed in a desktop browser against test data |
| Backups and restore | Partly | The install script was re-run on the LXC, which sets up the nightly timer; a restore with `restore.sh` has not been tried there |
| Service status module | Not confirmed | Checks are tested against a local web server; not yet pointed at real services |
| Pi health, restart browsers, reboot | Not confirmed | Readings come from Linux and Raspberry Pi files that do not exist on the development PC; reboot depends on what the desktop user is allowed to do |
| Fade between items | Not confirmed on the Pi | Watched working in desktop Chrome; smoothness on the Pi is unknown |
| Split panes that hide when empty | Confirmed | Marc reported it running smoothly on 2026-10-05; which modules he tried it with was not recorded |
| 3D printers | Not confirmed | Rendered in desktop Chrome at four box sizes against a stand-in Home Assistant serving states copied from Marc's H2S and P1S (2026-11-13). Not yet run against the real Home Assistant or on a Pi; the camera picture rate on a Pi 5 needs watching |
| World clocks, Countdown, Notice, Image, Photo frame, Board, Sun and moon, Air quality, QR code | Not confirmed | Each was rendered in desktop Chrome at two box sizes; sun and air used live data for Towcester. None has run on the Pi, and the QR codes have not been scanned with a phone |
| Rotating cells in a split screen | Not confirmed on the Pi | Watched cycling in desktop Chrome, skipping an item with nothing to show |
| Send to screen | Not confirmed | Server side is tested; the bookmark button, phones and the Android share menu have not been tried |
| Flights overhead | Not confirmed on the Pi | Rendered in headless Chromium against live adsb.lol data at 1080 x 1920, 1920 x 1080, 2560 x 1080 and 540 x 480. To check on the Pi: CPU use full screen on a 1080 x 2560 portrait output with labels and tracks on (markers only move on the 5-second update), the same in a split pane beside another animating module, and that OpenStreetMap tiles and planespotters.net photos load from the Pi's network. Route lookups (adsb.lol routeset) were down during the build, so the route row has only been seen in tests |
| Home Assistant over MQTT | Not confirmed | Run end to end against a throwaway local broker (discovery, state, a playlist change from the HA side, last will). Not yet connected to the real broker at 192.168.4.121, so nothing has been seen in Home Assistant itself; the alert blueprint has never been imported |

Open question from v1: the agent's poll timeouts were on Wi-Fi and are expected to stop on Ethernet.

## TRMNL e-ink (docs/specs/trmnl-eink.md)

| Question | Status | Finding |
|---|---|---|
| 1. Which BWRY generation | Confirmed | Gen 1. `esptool chip-id` over USB in flashing mode reported an ESP32-C3 (QFN32, revision v0.4, 4 MB embedded flash) on 2026-11-17. So: model `og_4clr`, firmware build `trmnl_4clr`, 2.4 GHz Wi-Fi only, battery read as a voltage, and no way for the device to tell it is on USB power. The `Model` header has not been seen yet |
| Phase 1 server (device API, renderer, footer, show on demand) | Not confirmed | Built 2026-11-17. Run end to end on the development machine against a pretend device (curl with the firmware's headers) and real headless Chromium: adopt, playlist, meal plan from a stand-in HomeForm, a content override, the red "Data from" footer with stale weather data. The pictures were checked to be 800 x 480, 2-bit indexed PNGs holding only the four inks. Never run against the real BWRY, the LXC's Chromium install, or Home Assistant |
| 2. Plain `http://` server address accepted by the firmware | From the source, yes; to confirm on the device | The Wi-Fi setup page has a custom server field that takes `http://` or `https://`, and the HTTP client only uses TLS for `https://` addresses. Saving a different server clears the device's stored key, so it calls `/api/setup` here and turns up as a new display |
| 3. Unchanged `filename`: does the panel stay untouched? | To check | From the source the image is not downloaded again; whether the panel refreshes is not clear |
| 4. Time for one wake, and for one four-colour refresh | To check | |
| 5. Red and yellow clean; dithered photos acceptable | To check | |
| 6. Smallest `refresh_rate` honoured | To check | The server sends 20 while a picture is being drawn and 60 on mains |
| 7. Largest PNG accepted | To check | The meal plan picture is under 6 KB |
| Calendar and Home Assistant sensors on e-ink | Not confirmed | Marked for e-ink and styled by the shared rules, but not drawn with live data |
| First contact with the real BWRY | Confirmed | 2026-11-17, firmware 1.8.19. Pointed at `http://192.168.4.70:8080` from its Wi-Fi setup, it called `/api/setup` and appeared as "New e-ink display 00180C" (so a plain `http://` address works, item 2). The panel then showed the firmware's built-in "Please visit trmnl.com/start" screen and made no `/api/display` call for over three minutes; after a power-cycle it called `/api/display` (wake reason `powercycle`, 3.49 V, -68 dBm) and was offered its playlist's picture with a 59 minute sleep. Whether the picture drew correctly is not recorded yet |
| 5. Dithered photos on the BWRY | Confirmed | 2026-11-17. Plain Floyd-Steinberg left photos covered in black spots. After the rewrite in `eink._dither_photo` (tones stretched, faint colours taken to grey, inks matched by how they look, Atkinson diffusion), Marc checked one photo on the panel through a one-item playlist and was happy with it. The ink colours in `INK_LOOKS` are still estimates |
| Frame margins | Confirmed | 2026-11-17. The frame hides about 1.2 mm at the top and 3 mm on the other sides. Insets of 7, 15, 16 and 15 pixels (top, right, bottom, left) were set and the panel reported as working |
| Split screens and small text on the BWRY | Confirmed | 2026-11-17. A 3 by 2 split (3D printers, SABnzbd, Home Assistant gauges) first came out with 9 to 10 pixel text that broke up on the panel. With the display's smallest text at 18 pixels Marc reported it working well. The server had been drawing all e-ink text in WenQuanYi Zen Hei (a single-weight CJK fallback); Inter was installed afterwards and the page confirmed to use it at weight 600, but how that looks on the panel is not recorded yet |

## AWTRIX pixel clocks (docs/specs/awtrix.md)

Checked on 2026-12-21 on the second Ulanzi TC001 (`awtrix-awtrix2`, 192.168.4.199, AWTRIX 0.98, MQTT prefix `awtrix2`), through the test panel and a watch on the broker.

| Question | Status | Finding |
|---|---|---|
| 1. Firmware version; matrix size in `/api/stats` | Confirmed | 0.98. `matrix` is `true` (a flag), not a size, so the server keeps its 32 x 8 default. The address is `ip_address`, not `ip`. Also there: `uid` (`awtrix_735084`), `bat_raw`, `ldr_raw`, `ram`, `messages`, `indicator1`–`3` as booleans, and `app`, the app on the matrix now (`Time`, a custom app's name, or `Notification` while one shows) |
| 2. `pos`, `duration`, `lifetime`, `lifetimeMode` on a custom app | Confirmed | A custom app with text, colour, progress bar and `duration: 10` showed and joined the rotation: `/api/loop` then read `{"Time": 0, "vstest": 1}` (name to position), and `/api/switch {"name": …}` jumped to it. `pos` is ignored: apps sent with `pos` 0 and 5 were added at the end, in the order sent. `lifetime` 4 and 20 with `lifetimeMode` 0 or 1 did nothing over two and a half minutes: the apps stayed and no stale border showed. So the server keeps order by re-sending, and does not rely on lifetime |
| 3. Custom apps after a restart | To check | |
| 4. Held notification sent again with `stack: false` | To check | A held notification with `wakeup` and an RTTTL tune showed, beeped (sound is on by default) and stayed until the middle button dismissed it. Replacing one in place not tried yet |
| 5. Button topics and payloads | Confirmed | `<prefix>/stats/buttonLeft`, `buttonSelect` (the middle button) and `buttonRight`: `1` on press, `0` on release about 0.2 s later, not retained. The same presses also go to the firmware's Home Assistant state topics `<prefix>/<MAC without colons>/<uid number>_btnL`, `_btnM`, `_btnR` `/stat_t` as `ON` / `OFF`. Left and right also move the clock's own rotation, and the middle button dismisses a notification, so the firmware acts on the press itself as well as reporting it |
| 6. Characters beside an icon before scrolling | Confirmed | Six digits (each 3 pixels and a gap) in the 24 pixels beside an icon; wider letters fit fewer. Short text is centred in that space. `°` draws as a small 2 x 2 ring |
| 7. Getting icons onto the clock | Confirmed | Not needed: `icon` takes an 8 x 8 **JPEG** as a base64 string and draws it at once. The same picture as PNG or GIF drew nothing. Colours come through close (a green of 200 read back as 151 from `/api/screen`); saving without chroma subsampling keeps each pixel its own colour |
| 8. `TIM` on and off without a restart | Confirmed, no | `/api/settings {"TIM": false}` answered 200 but `/api/loop` still listed Time a second later, and after setting it back. Assume the built-in apps change only after a restart |
| 9. Calls with basic auth set | To check | |
| Brightness through `/api/settings` | Confirmed | 2026-12-21. `{"ABRI": false, "BRI": 20}` and then `BRI` 200 took effect at once (`bri` in the stats followed). `{"ABRI": true}` switched to the light sensor: at 3 lux it went to 11. Unlike `TIM`, no restart needed. `/api/screen` reports colours before brightness, so the live view doesn't dim |
| Live view (`/api/screen`) | Confirmed | Returns a JSON list of 256 colours as integers, row by row, 0 for an unlit pixel |
| Readings over MQTT | Confirmed | The firmware publishes its readings every 10 s to `<prefix>/<MAC>/<uid number>_bat`, `_temp`, `_hum`, `_lux`, `_sig`, `_ram`, `_up`, `_ip_address`, `_bri` (`Manual` or a level) `/stat_t`, and the app on the matrix to `…_app/stat_t` as soon as it changes, all retained on connect. A retained `app` can be stale: it still read `Notification` after the notification had been dismissed, until the next change |
| Network | Found | The clock answers slowly: pings took 220 to 1,240 ms at -30 dBm, which looks like Wi-Fi power saving, so the 3 s call timeout is about right and the live view lags. After first joining Wi-Fi it answered the wired LAN's ARP but nothing else: no ping, no HTTP and no MQTT (it kept asking for the broker's MAC and got no answer back). Marc's PC on 192.168.4.50 could open its web page throughout. A power-cycle cured it. If a clock goes deaf to the servers again, check which access point or mesh node it is on |

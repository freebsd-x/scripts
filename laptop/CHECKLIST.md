# Laptop checklist

Things to try by hand on a laptop running the FreeBSD-X desktop, and what should
happen. Written for the ZenBook 13 (UX331UAL), but nothing in it is specific to it.

**Before you start**

- Save your work: tests 3, 4 and 12 put the laptop to sleep.
- Run `hwreport` once and keep the file it writes.
- For each test:
  1. Run `laptop/laptop-log.sh mark` in the Terminal.
  2. Do the test.
  3. Run `laptop/laptop-log.sh show` and paste its output next to the result.

Write down the result of each test as **pass**, **fail** (and what happened
instead), or **n/a**.

## Power

1. **Battery on the taskbar.** Unplug the charger.
   - Expect: the battery icon shows a percentage and stops showing the plug within
     a few seconds. Plug it back in: the plug returns.
   - Note how long each change took: about a second (the kernel says so at once; before
     2026-12-30 the desktop looked only every 30 seconds).
   - Log: `[event] On battery (N%)`, then `[event] Plugged in (battery N%)`.
2. **Battery in Settings.** Open Settings, Power, Battery; and Battery Health in Quick Settings.
   - Expect: the same percentage as the taskbar, and a time left while unplugged
     ("2 h 10 min left", also in Quick Settings). Plugged in and charging: "Charging,
     full in …". Battery Health shows the battery's wear.
   - Running low (only if you're happy to run it down, plugged in nearby): at 20% a
     "Battery low" notice; at 10% another, and Battery Saver turns on by itself (the
     screen dims to 30%); plugging in turns it off again. At 5% a "Plug in now" notice,
     and a minute later, still unplugged, it locks and sleeps.
   - Log: `[event] Battery Saver on: battery at N%`, `[event] [WARN] Battery nearly empty …`.
3. **Sleep from the menu.** Choose Sleep from the power menu. Wait 30 seconds, then
   press a key or open the lid.
   - Expect: the screen goes dark and the power light changes.
   - On wake, expect the lock screen. After you log in, expect all of these to
     work again: Wi-Fi, sound, the touchpad, and the brightness keys.
   - Log: `[event] Going to sleep …`, then `[event] Woke from sleep …` (`xlog --events`).
   - If it says `[event] [WARN] Didn't sleep: the kernel refused (…)` instead, with a
     "This computer didn't sleep" notice, the computer stayed on: the reason is the
     driver's. `hw.xdrm_intel.panel_off` in it: run `sudo sh kernel/xdrm/hwtest/default.sh`
     again (it now turns that on) and restart.
4. **Close the lid.** In Settings, Power, set "When Lid Closes" to Sleep.
   Close the lid for 30 seconds, then open it.
   - Expect: the same as test 3.
   - Log: `[event] Lid closed`, then `[event] Lid opened`.
   - With the setting on "Nothing", expect only the screen to go dark.
5. **Leave it alone.** Don't touch anything for the time set under Settings,
   Lock Screen, "Turn Screen Off After" (pick 2 m for the test).
   - Expect: the screen dims, then goes dark, and stays dark until you touch a key
     or the touchpad.
   - Log: the `[event] Screen on, woken by …` line names what woke it. Write it down if you
     didn't touch it.
   - Expect no `[loop] the desktop stood still` line just after `[event] Screen off`: going
     dark doesn't wait for the panel's power (about 0.65 s each time, before).
6. **Heat and fan.** With nothing open, plugged in, run
   `sysctl -n hw.acpi.thermal.tz0.temperature dev.cpu.0.freq` a few times over a
   minute.
   - Expect: under about 55°C, and a CPU frequency that drops when idle.
   - Note the power profile in Settings, Power Profiles (Performance, Balanced,
     Power-Saver), and whether changing it changes the numbers.

## Screen and keys

7. **Brightness keys.** Press brightness down and up, from the dimmest to the
   brightest.
   - Expect: the screen changes in even steps, a level indicator shows, and the
     dimmest step is still readable.
   - Log: `[BacklightService]` lines.
8. **Volume keys.** Press mute, volume down and volume up.
   - Expect: an indicator shows the level, and the sound changes.
9. **Other function keys.** Press each remaining top-row key (keyboard backlight,
   screen switch, airplane mode, touchpad off, and the like).
   - Note which ones do something and which do nothing.
10. **External screen.** Plug in an HDMI monitor, then unplug it.
    - Expect: on plugging in, the desktop extends onto it within a few seconds, and
      Settings, Display shows both screens.
    - Expect: on unplugging, windows on it move back to the laptop's screen.
    - With the laptop started while the monitor is plugged in, expect the same desktop on
      both, not a refusal ("more than one screen is on" in `dmesg`). (HDMI only;
      DisplayPort is still refused.)
    - Sound on it: in Settings, Sound, choose the monitor as the output and press Test.
      Expect a short note from the left, then one from the right, from the monitor's
      speakers. `dmesg | grep 'monitor on'` ends with `, sound (clock control 0x…)`;
      note that value, and whether you heard it.
    - Log: `[DisplayService]` lines; `[AudioService] Stream N opened by Settings`.

## Input

11. **Touchpad.**
    - A one-finger tap should click, and a two-finger tap should right-click.
    - Two fingers should scroll, in the direction set by "Natural scroll" under
      Mouse & Pointer in Quick Settings. "Tap to click" there should turn tapping
      on and off.
    - The pointer shouldn't move while you type.
    - With two or three windows open, three fingers: slide right, and the Alt+Tab
      pictures follow your fingers; lift them, and the one they stopped at is in front.
      Slide left goes the other way; out and back to where you started changes nothing.
    - Three fingers down: every window goes into the taskbar (the desktop shows). Up, or
      down again: they all come back, the one that was in front still in front.
    - Note how far you had to move for each, and whether it felt too sensitive or too stiff.
      Log: `[wm] Swipe …` lines (`xlog --from wm`).
    - Note any gesture that does something unexpected.

## Sound

12. **Speakers and headphones.** Play something in Music Player.
    - Expect: it plays through the laptop's speakers, not HDMI.
    - Plug in headphones: it moves to them. Unplug them: it moves back.
    - Put the laptop to sleep and wake it: it still plays.
    - Note which output Settings, Sound, Output shows as chosen. Its Test button plays a
      short note on the left, then on the right: each from its own side.
    - Log: `[AudioService]` lines.

## Network

13. **Wi-Fi.**
    - From Quick Settings, join your network. Note how long it takes.
    - Run `fetch -o /dev/null https://download.freebsd.org/ftp/README.TXT` in the
      Terminal: it should work.
    - Walk to a far room and back: it should stay connected.
    - Turn Wi-Fi off and on in Quick Settings: it should rejoin by itself.
    - Log: `[NetworkService]` lines.
14. **Bluetooth.** In Settings, Bluetooth, turn it on and pair one device: a mouse,
    keyboard or headset.
    - Expect: it's found and pairs, and it works.
    - After sleep and wake, it should reconnect.
    - Note the device's name and type. Most new earbuds and many new mice are
      "Bluetooth Low Energy" only, which FreeBSD doesn't support yet. Not finding
      them is expected; note it anyway.
    - Log: `[BluetoothService]` lines.

## Battery and plugged in

15. **One setting for each.** In Settings, Power, set "Sleep After, On Battery" to
    5 m and "Sleep After, Plugged In" to Never. In Lock Screen, set "Turn Screen
    Off After, On Battery" to 2 m and "Plugged In" to 10 m.
    - Unplug and leave it alone: the screen goes off after 2 minutes, and it
      sleeps after 5. Plugged in, the screen goes off after 10 and it never sleeps.
    - Brightness: plugged in, set it high with the keys; unplug and set it low.
      Plug in again: it goes back to high. Unplug: back to low.
    - Log: `xlog --events` shows "On battery" and "Plugged in";
      `[BacklightService]` lines show "brightness N%".

## Afterwards

Run `hwreport` again, and send both reports with your notes.

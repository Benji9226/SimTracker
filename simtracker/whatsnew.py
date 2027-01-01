"""The "What's new" notes: shown once in a window the first time a new version is opened (for example right after an update), and any time from the
link at the bottom of the page.

The notes are part of the program itself, so showing them needs no internet. Add a new entry at the top of NOTES for every release.
Which version the user last saw is remembered in data/settings.json ("seen_version").
"""
from __future__ import annotations

from simtracker import settings
from simtracker.version import VERSION

NOTES = [
    {"version": "1.3.6", "title": "Better spotter and delta bar fix", "items": [
        ("A new voice", "The spotter has a new, clearer voice that is built into SimTracker, so it sounds the same on every computer."),
        ("Calmer in a pack", "The spotter finishes what it is saying and then only says what is still true. It waits for a real gap before it says clear, and "
         "says still there much less often."),
        ("Damage after a crash", "About two seconds after a crash it says what is damaged and where: body, suspension, a puncture or a lost part. Cars around you always "
         "come first, and light scratches are not mentioned. This part is new and has not been tested in many real crashes yet."),
        ("Delta bar stops in the garage", "It only counts on a real timed lap now. In the garage, in the pit lane and on the out lap it says NOT ON A LAP."),
    ]},
    {"version": "1.3.5", "title": "Spotter", "items": [
        ("A voice that watches the cars around you", "It says car left, car right, cars both sides, still there, and clear when they are gone. Switch it on with the Spotter "
         "button at the top of the page. SimTracker remembers your choice and starts it by itself next time."),
        ("Fast car behind", "It warns you when a much faster car, such as a Hypercar, is about to catch you."),
        ("When it is silent", "In the pits, in qualifying, on the formation lap and when you drive slower than 36 km/h."),
        ("Keep using your mirrors", "The spotter helps, but it can be wrong."),
    ]},
    {"version": "1.3.4", "title": "Setup page removed", "items": [
        ("The Setup page is gone", "It did not give advice you could rely on, so it has been taken out. Your saved laps are not touched."),
        ("A quiet black window", "SimTracker no longer writes anything in the black window. Closing that window still stops SimTracker."),
    ]},
    {"version": "1.3.3", "title": "Delta bar change and bug fixes", "items": [
        ("Delta bar: your best lap of this session", "The delta bar now compares you with your own best lap of this session, and no longer runs off into huge minus numbers. "
         "It says NO LAP YET until you have finished one lap. The Ref circle on the Compare laps page now only sets the lap for the Sectors overlay."),
        ("Friends' laps can be imported again", "Importing a lap file from a friend always failed. It works now."),
        ("Sectors overlay: the right lap to compare with", "It compares you with your own best lap on this exact layout in the car class you are driving, until you pick "
         "another lap with a Ref circle. Timing starts when you cross the start line, not when you leave the garage."),
        ("Sectors overlay: fixes", "It forgets the old sector lines when you change track, and sectors without a gap yet are no longer drawn as a grey block."),
        ("Compare laps", "Clicking quickly between laps always shows the lap you clicked last, and deleting the lap you were checking no longer breaks the page."),
        ("Safer files and updates", "Settings and turn names can no longer be lost when saving goes wrong, and updating works in folders with letters like å or ø."),
    ]},
    {"version": "1.3.2", "title": "Delta bar and sector overlays", "items": [
        ("Two new overlays", "The header now has three switches: Pedals, Delta bar and Sectors. Each is its own small window on top of the game that you drag where you want it. "
         "The delta bar shows how far ahead (right, cyan) or behind (left, orange) a reference lap you are. Sectors lists S1, S2 and S3 with their times and gaps, and "
         "the best, last and reference lap. They start from zero on every lap."),
        ("Pick the reference lap with the Ref circle", "The lap you pick with a Ref circle on the Compare laps page is also the lap the delta overlays compare you with. "
         "It can be a lap from the session or any saved lap, including friends' and rivals' laps. Without a pick they use your best lap on the track."),
        ("Time gap chart", "The gap in the hover label of the time gap chart now shows three decimals with a plus or minus sign."),
    ]},
    {"version": "1.3.1", "title": "Missing laps fixed", "items": [
        ("Laps that went missing are back", "When you drove several runs of the same car on the same track in one day, laps from different runs could get mixed up, and SimTracker "
         "then left those laps out. Runs are now kept apart, so all your real laps show up again."),
        ("No more warning messages", "The black window no longer fills up with warning lines."),
    ]},
    {"version": "1.3.0", "title": "Setup page, in-game overlay and a new look", "items": [
        ("Overlay on top of the game", "Press \"Show overlay\" at the top of the page to get a small window over the game with a live graph of your throttle and brake "
         "and your speed. Yellow dots on the throttle line show traction control working, white dots on the brake line show ABS. The closer the dots, "
         "the harder it hits. Drag it where you want it; right-click it to close it. It shows when the game runs borderless or windowed (not fullscreen)."),
        ("New Setup page", "Shows how often traction control and ABS step in and at which corners, how hot the edges of your tyres run, your pressures and "
         "brake temperatures, and compares two of your setups side by side. It only uses your own laps."),
        ("Turn by turn: on the power", "Under each turn it now also says how much earlier or later you got back on the power compared with the lap you check against."),
        ("A new look", "The whole program, its charts and the overlay have a new dark neon style."),
    ]},
]


def _key(version: str) -> tuple:
    out = []
    for part in str(version).split("."):
        try:
            out.append(int(part))
        except ValueError:
            out.append(0)
    return tuple(out)


def status(everything: bool = False) -> dict:
    """What to show: `show` is True when this version has not been shown yet. After an update, the notes of every version newer than the one last seen are
    included (a user who skipped a version sees both); the first time ever, only the notes of this version."""
    seen = settings.load().get("seen_version")
    if everything:
        notes = NOTES
    elif seen:
        notes = [n for n in NOTES if _key(n["version"]) > _key(seen) and _key(n["version"]) <= _key(VERSION)]
    else:
        notes = [n for n in NOTES if n["version"] == VERSION]
    return {"version": VERSION, "show": bool(notes) and not everything and seen != VERSION, "notes": [
        {"version": n["version"], "title": n["title"], "items": [{"title": t, "text": x} for t, x in n["items"]]} for n in notes]}


def mark_seen() -> None:
    settings.save({"seen_version": VERSION})
